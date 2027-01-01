"""Close an account that somebody misuses, or open it again. Only a person runs this:

    docker compose exec app python -m app.suspend 7
    docker compose exec app python -m app.suspend 7 --undo
"""
import argparse

from app import logins


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("account_id", type=int)
    parser.add_argument("--undo", action="store_true", help="open it again. The person must log in again")
    args = parser.parse_args()
    if not logins.suspend(args.account_id, undo=args.undo):
        raise SystemExit(f"There is no account {args.account_id}")
    print(f"Account {args.account_id} is {'open again' if args.undo else 'closed, and its sessions have ended'}")


if __name__ == "__main__":
    main()
