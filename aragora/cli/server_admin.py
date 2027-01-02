"""Look up an account and print the setting that makes it a server administrator.

Run it on the server: ``python -m aragora.cli.server_admin <email>``
"""

from __future__ import annotations

import argparse
import os


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m aragora.cli.server_admin",
        description="Look up an account and print the setting that makes it a server administrator.",
    )
    parser.add_argument("email", help="Email address the account signs in with")
    parser.add_argument(
        "--data-dir", help="The server's data folder, if it isn't the default (SQLite only)"
    )
    args = parser.parse_args(argv)
    if args.data_dir:
        os.environ["ARAGORA_DATA_DIR"] = args.data_dir

    from aragora.server.server_admins import SERVER_ADMIN_SETTING, server_admin_ids
    from aragora.storage.user_store import get_user_store

    store = get_user_store()
    location = getattr(store, "db_path", "the configured PostgreSQL database")
    user = store.get_user_by_email(args.email) if store is not None else None
    if user is None or not user.is_active:
        print(f"No active account uses {args.email} in {location}.")
        print("If the server keeps its data somewhere else, pass that folder with --data-dir.")
        return 1

    print(f"Found in {location}:")
    print(f"  Name:    {user.name or '(none)'}")
    print(f"  Created: {user.created_at}")
    print(f"  User id: {user.id}")
    print("Anyone can register with any address, so make sure this is the right person's account.")
    print("\nStart the server with this setting:")
    print(f"  {SERVER_ADMIN_SETTING}={','.join(sorted(server_admin_ids() | {user.id}))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
