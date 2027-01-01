import uuid

from sqlalchemy import (DDL, BigInteger, Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, Identity, Index, Integer, String, Text,
                        event, func, text)
from sqlalchemy.dialects.postgresql import JSONB, UUID, ExcludeConstraint
from sqlalchemy.orm import relationship
from app.database.database import Base

# Lets one GiST index compare plain numbers (the unit) together with date ranges.
event.listen(Base.metadata, "before_create", DDL("CREATE EXTENSION IF NOT EXISTS btree_gist"))

class Guest(Base):
    __tablename__ = "guests"
    
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), index=True)
    email = Column(String(255), unique=True, index=True)
    phone = Column(String(50))
    reservations = relationship("Reservation", back_populates="guest")

class Account(Base):
    """The login of a guest or of a person who works here. Apart from the guests, so that no list of guests can ever
    contain a password hash. `role` is written down, and never guessed from a missing guest."""
    __tablename__ = "accounts"
    __table_args__ = (
        CheckConstraint("(role = 'guest' AND guest_id IS NOT NULL) OR (role = 'staff' AND guest_id IS NULL)",
                        name="guest_or_staff"),
    )
    
    id = Column(Integer, primary_key=True)
    email = Column(String(255), unique=True, nullable=False)  # in small letters
    password_hash = Column(String(255), nullable=False)
    role = Column(String(20), nullable=False)
    guest_id = Column(Integer, ForeignKey("guests.id", ondelete="CASCADE"), unique=True)
    suspended_at = Column(DateTime(timezone=True))  # nobody can use it, until a person opens it again. See app/suspend.py

class LoginSession(Base):
    __tablename__ = "sessions"
    
    token_hash = Column(String(64), primary_key=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)

class Unit(Base):
    __tablename__ = "units"
    
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), unique=True, index=True)
    description = Column(Text)
    capacity = Column(Integer)
    is_available = Column(Boolean, default=True)
    reservations = relationship("Reservation", back_populates="unit")

class Reservation(Base):
    __tablename__ = "reservations"
    # Safety net: Postgres refuses two active reservations for one unit on the same
    # night, even if the app forgets to check. "[)" leaves out the check-out day.
    __table_args__ = (
        ExcludeConstraint(
            ("unit_id", "="),
            (text("daterange(check_in_date, check_out_date, '[)')"), "&&"),
            name="no_double_booking",
            using="gist",
            where=text("status = 'active'"),
        ),
    )
    
    id = Column(Integer, primary_key=True, index=True)
    guest_id = Column(Integer, ForeignKey("guests.id", ondelete="CASCADE"))
    unit_id = Column(Integer, ForeignKey("units.id", ondelete="CASCADE"))
    check_in_date = Column(Date, index=True)
    check_out_date = Column(Date, index=True)
    status = Column(String(50), default="active")
    created_at = Column(Date, server_default=func.current_date())
    
    guest = relationship("Guest", back_populates="reservations")
    unit = relationship("Unit", back_populates="reservations")

class OutboxMessage(Base):
    """A message that still has to be sent. It is deleted when the broker has it, so usually this table is almost empty."""
    __tablename__ = "outbox"
    __table_args__ = (Index("outbox_next", "destination", "position"),)
    
    position = Column(BigInteger, Identity(), primary_key=True)  # the order of sending
    id = Column(UUID(as_uuid=True), nullable=False, default=uuid.uuid4)
    destination = Column(String(50), nullable=False)
    key = Column(String(100), nullable=False)
    body = Column(JSONB, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
