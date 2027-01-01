"""A bad release of the booking service: the new login form cuts a password after 20 characters. So everybody with a longer one
gets the answer that it is wrong."""
from app import logins
from app.main import app  # noqa: F401  (uvicorn runs this)

normal = logins.log_in


def log_in(email, password, source):
    return normal(email, password[:20], source)


logins.log_in = log_in
