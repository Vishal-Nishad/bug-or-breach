from sqlalchemy import DDL, Column, Integer, String, Date, ForeignKey, Boolean, Text, event, func, text
from sqlalchemy.dialects.postgresql import ExcludeConstraint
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