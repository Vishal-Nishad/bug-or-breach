from fastapi import APIRouter, Depends, HTTPException, Header, Query, Request
from typing import Annotated, List, Optional

from app import logins
from app.logins import Who, signed_in, staff_only
from app.database.database import SessionLocal
from app.crud import crud
from app.schemas import schemas
from app.utils.cache import get_cached_units, set_cached_units, invalidate_units_cache
from app.utils.idempotency import check_idempotency, save_idempotent_response, clear_idempotency_key

router = APIRouter()

# Every endpoint uses the database only inside `with SessionLocal()`, and builds its reply there.
# Never use a session from `Depends`. FastAPI keeps it until the reply is built, and for that it needs a
# second free thread. In a rush all threads waited for a connection, and all connections waited for a thread.
# `signed_in` may stand in `Depends`: it has given its connection back before the endpoint starts.

# Nobody gets everything with one request
Skip = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=100)]

def only_own(who: Who) -> Optional[int]:
    """The guest whose rows this person may see, or None for all."""
    return None if who.is_staff else who.guest_id

def check_own(who: Who, guest_id: Optional[int]) -> None:
    """A guest books only for themselves."""
    if guest_id is not None and not who.is_staff and guest_id != who.guest_id:
        raise HTTPException(status_code=403, detail="You can only book for yourself")

def seen(request: Request, rows: list) -> list:
    """Give the rows back, and write into the log line of this request how many there are."""
    request.state.records = len(rows)
    return rows

def booking_error(e: ValueError) -> HTTPException:
    """Turn a rule that failed into the right HTTP status."""
    message = str(e)
    if "already reserved" in message or "already exists" in message:
        return HTTPException(status_code=409, detail=message)
    if "not found" in message:
        return HTTPException(status_code=404, detail=message)
    return HTTPException(status_code=400, detail=message)

@router.post("/sessions/", response_model=schemas.LoginResponse)
def log_in(login: schemas.Login, request: Request):
    """Send an email and a password, and get a token for the other requests."""
    # Nginx sets this header itself, so a client behind Nginx cannot lie. On port 8080 there is no Nginx
    source = request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown")
    session = logins.log_in(login.email, login.password.get_secret_value(), source)
    if not session:
        # The same words for both, so that nobody can find out who has an account
        raise HTTPException(status_code=401, detail="The email or the password is wrong")
    token, expires_at, guest_id = session
    return schemas.LoginResponse(token=token, expires_at=expires_at, guest_id=guest_id)

@router.delete("/sessions/", status_code=204, dependencies=[Depends(signed_in)])
def log_out(authorization: Annotated[str, Header(include_in_schema=False)]):
    """End the session of this token. Others of the same person stay open."""
    logins.log_out(authorization.split(" ", 1)[1])

@router.post("/staff/", response_model=schemas.StaffResponse, dependencies=[Depends(staff_only)])
def create_staff(staff: schemas.StaffCreate):
    """The first one comes from the settings STAFF_EMAIL and STAFF_PASSWORD."""
    if not logins.add_staff(staff.email, staff.password.get_secret_value()):
        raise HTTPException(status_code=409, detail="An account with this email already exists")
    return schemas.StaffResponse(email=staff.email)

@router.post("/guests/", response_model=schemas.GuestResponse)
def create_guest(guest: schemas.GuestCreate):
    """Make an account. For this, nobody needs a login."""
    password_hash = logins.hash_password(guest.password.get_secret_value())  # slow, so before the connection is taken
    try:
        with SessionLocal() as db:
            return schemas.GuestResponse.model_validate(crud.create_guest(db=db, guest=guest, password_hash=password_hash))
    except ValueError as e:
        raise booking_error(e)

@router.get("/guests/", response_model=List[schemas.GuestResponse])
def read_guests(request: Request, skip: Skip = 0, limit: Limit = 100, who: Who = Depends(signed_in)):
    """Staff see all guests, by page. A guest sees only themselves."""
    with SessionLocal() as db:
        return seen(request, [schemas.GuestResponse.model_validate(g)
                              for g in crud.get_guests(db=db, skip=skip, limit=limit, guest_id=only_own(who))])

@router.post("/units/", response_model=schemas.UnitResponse, dependencies=[Depends(staff_only)])
def create_unit(unit: schemas.UnitCreate):
    try:
        with SessionLocal() as db:
            response = schemas.UnitResponse.model_validate(crud.create_unit(db=db, unit=unit))
    except ValueError as e:
        raise booking_error(e)
    invalidate_units_cache()
    return response

@router.get("/units/", response_model=List[schemas.UnitResponse])
def read_units(skip: Skip = 0, limit: Limit = 100):
    # 1. Try to read from Redis cache
    cached_units = get_cached_units(skip=skip, limit=limit)
    if cached_units is not None:
        return cached_units
    
    # 2. On cache miss, fetch from PostgreSQL
    with SessionLocal() as db:
        units = [schemas.UnitResponse.model_validate(u) for u in crud.get_units(db=db, skip=skip, limit=limit)]
    
    # 3. Store serialized data in Redis with 60s TTL
    set_cached_units(skip=skip, limit=limit, units_data=[u.model_dump() for u in units], ttl=60)
    
    return units

@router.post("/reservations/", response_model=schemas.ReservationResponse)
def create_reservation(
    reservation: schemas.ReservationCreate,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    who: Who = Depends(signed_in)
):
    check_own(who, reservation.guest_id)

    # 1. Network retry check via Idempotency-Key. The client chooses the key, so it counts only for this account.
    # Otherwise somebody with the same key would get the booking of another guest as the answer
    if idempotency_key:
        idempotency_key = f"{who.account_id}:{idempotency_key}"
        in_progress, cached_receipt = check_idempotency(idempotency_key)
        if cached_receipt:
            return cached_receipt
        if in_progress:
            raise HTTPException(
                status_code=409,
                detail="A reservation request with this Idempotency-Key is currently in progress."
            )

    # 2. Execute reservation with PostgreSQL Row-Level Locking
    try:
        with SessionLocal() as db:
            db_reservation = crud.create_reservation(db=db, reservation=reservation)
            response = schemas.ReservationResponse.model_validate(db_reservation)
    except ValueError as e:
        if idempotency_key:
            clear_idempotency_key(idempotency_key)
        raise booking_error(e)
    except Exception as e:
        if idempotency_key:
            clear_idempotency_key(idempotency_key)
        raise e

    # 3. Invalidate unit cache so availability is immediately fresh
    invalidate_units_cache()

    # 4. Save response in Redis for network retry protection
    if idempotency_key:
        save_idempotent_response(idempotency_key, response.model_dump(mode="json"))

    # The confirmation email is in the outbox now, and the relay sends it
    return response

@router.get("/reservations/", response_model=List[schemas.ReservationResponse])
def read_reservations(request: Request, skip: Skip = 0, limit: Limit = 100, who: Who = Depends(signed_in)):
    """Staff see all bookings, by page. A guest sees only their own."""
    with SessionLocal() as db:
        return seen(request, [schemas.ReservationResponse.model_validate(r)
                              for r in crud.get_reservations(db=db, skip=skip, limit=limit, guest_id=only_own(who))])

@router.put("/reservations/{reservation_id}", response_model=schemas.ReservationResponse)
def update_reservation(reservation_id: int, reservation_update: schemas.ReservationUpdate, who: Who = Depends(signed_in)):
    check_own(who, reservation_update.guest_id)
    try:
        with SessionLocal() as db:
            updated = crud.update_reservation(db=db, reservation_id=reservation_id, reservation_update=reservation_update,
                                              guest_id=only_own(who))
            response = schemas.ReservationResponse.model_validate(updated)
    except ValueError as e:
        raise booking_error(e)
    invalidate_units_cache()
    return response
