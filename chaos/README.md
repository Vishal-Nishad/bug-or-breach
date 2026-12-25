# Failures and attacks

Breaks the demo system on purpose, and repairs it. It can only touch the containers of this project.

**Status:** 3 faults working (Stage 1)

```powershell
python chaos/break.py traffic --minutes 5   # users, in its own window
python chaos/break.py slow-v2               # a slow release as v2
python chaos/break.py v2-errors             # a failing release as v2
python chaos/break.py redis-down            # stop Redis
python chaos/break.py fix                   # repair everything
```

Traffic is about 80% lists and 20% new bookings. Some bookings get 409, because the room is already taken.

Tests: `agent\.venv\Scripts\python -m pytest -q chaos/tests`
