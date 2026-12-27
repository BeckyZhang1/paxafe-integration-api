import argparse
from uuid import UUID

from app.inbox import replay


def main():
    parser = argparse.ArgumentParser(description="Replay a dead letter after fixing its cause")
    parser.add_argument("event_id", type=UUID)
    parser.add_argument("--reason", required=True)
    args = parser.parse_args()
    try:
        replay(args.event_id, args.reason)
    except ValueError as err:
        parser.error(str(err))
    print(f"Requeued {args.event_id}")


if __name__ == "__main__":
    main()
