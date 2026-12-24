from datetime import date, timedelta


def future(days: int) -> str:
    """A date relative to today, so the tests never expire."""
    return (date.today() + timedelta(days=days)).isoformat()
