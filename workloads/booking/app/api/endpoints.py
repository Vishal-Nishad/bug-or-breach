from fastapi import APIRouter, HTTPException, Header
from typing import List, Optional
from datetime import date

from app.database.database import SessionLocal
from app.crud import crud
from app.schemas import schemas
from app.worker import celery_app
from app.utils.cache import get_cached_units, set_cached_units, invalidate_units_cache
from app.utils.idempotency import check_idempotency, save_idempotent_response, clear_idempotency_key

router = APIRouter()

# Every endpoint uses the database only inside `with SessionLocal()`, and builds its reply there.
# Never use a session from `Depends`. FastAPI keeps it until the reply is built, and for that it needs a
# second free thread. In a rush all threads waited for a connection, and all connections waited for a thread.

def booking_error(e: ValueError) -> HTTPException:
    """Turn a rule that failed into the right HTTP status."""
    message = str(e)
    if "already reserved" in message or "already exists" in message:
        return HTTPException(status_code=409, detail=message)
    if "not found" in message:
        return HTTPException(status_code=404, detail=message)
    return HTTPException(status_code=400, detail=message)

@router.post("/guests/", response_model=schemas.GuestResponse)
def create_guest(guest: schemas.GuestCreate):
    try:
        with SessionLocal() as db:
            return schemas.GuestResponse.model_validate(crud.create_guest(db=db, guest=guest))
    except ValueError as e:
        raise booking_error(e)

@router.get("/guests/", response_model=List[schemas.GuestResponse])
def read_guests(skip: int = 0, limit: int = 100):
    with SessionLocal() as db:
        return [schemas.GuestResponse.model_validate(g) for g in crud.get_guests(db=db, skip=skip, limit=limit)]

@router.post("/units/", response_model=schemas.UnitResponse)
def create_unit(unit: schemas.UnitCreate):
    try:
        with SessionLocal() as db:
            response = schemas.UnitResponse.model_validate(crud.create_unit(db=db, unit=unit))
    except ValueError as e:
        raise booking_error(e)
    invalidate_units_cache()
    return response

@router.get("/units/", response_model=List[schemas.UnitResponse])
def read_units(skip: int = 0, limit: int = 100):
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
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")
):
    # 1. Network retry check via Idempotency-Key
    if idempotency_key:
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
            email_data = {
                "to_email": db_reservation.guest.email,
                "subject": "Reservation Confirmation",
                "template_name": "reservation_confirmation",
                "context": {
                    "guest_name": db_reservation.guest.name,
                    "unit_name": db_reservation.unit.name,
                    "check_in_date": reservation.check_in_date.strftime("%Y-%m-%d"),
                    "check_out_date": reservation.check_out_date.strftime("%Y-%m-%d"),
                    "reservation_id": db_reservation.id
                }
            }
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

    # 5. Send confirmation email through Celery
    celery_app.send_task('send_reservation_email', args=[email_data])

    return response

@router.get("/reservations/", response_model=List[schemas.ReservationResponse])
def read_reservations(skip: int = 0, limit: int = 100):
    with SessionLocal() as db:
        return [schemas.ReservationResponse.model_validate(r) for r in crud.get_reservations(db=db, skip=skip, limit=limit)]

@router.put("/reservations/{reservation_id}", response_model=schemas.ReservationResponse)
def update_reservation(reservation_id: int, reservation_update: schemas.ReservationUpdate):
    try:
        with SessionLocal() as db:
            updated = crud.update_reservation(db=db, reservation_id=reservation_id, reservation_update=reservation_update)
            response = schemas.ReservationResponse.model_validate(updated)
    except ValueError as e:
        raise booking_error(e)
    invalidate_units_cache()
    return response
