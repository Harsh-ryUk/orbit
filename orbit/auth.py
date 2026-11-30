"""Local users and revocable, expiring browser sessions. No default accounts.

Provision users from a trusted terminal: python -m orbit.auth add-user USER --role approver
"""
import argparse
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass
from getpass import getpass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COOKIE = "orbit_session"
CSRF_HEADER = "X-CSRF-Token"
ITERATIONS = 600_000
PERMISSIONS = {
    "viewer": frozenset({"read"}),
    "operator": frozenset({"read", "operate"}),
    "approver": frozenset({"read", "approve"}),
    "admin": frozenset({"read", "operate", "approve"}),
}
_USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")


class InvalidCredentials(Exception):
    pass


class LoginRateLimited(Exception):
    pass


@dataclass(frozen=True)
class User:
    username: str
    role: str

    @property
    def permissions(self):
        return PERMISSIONS.get(self.role, frozenset())

    def public(self):
        return dict(username=self.username, role=self.role, permissions=sorted(self.permissions))


def password_hash(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${salt.hex()}${digest.hex()}"


def password_matches(password, encoded):
    algorithm, iterations, salt, expected = encoded.split("$")
    if algorithm != "pbkdf2_sha256" or int(iterations) != ITERATIONS:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), ITERATIONS)
    return hmac.compare_digest(actual.hex(), expected)


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_token(session_token):
    return hmac.new(session_token.encode(), b"orbit-csrf-v1", hashlib.sha256).hexdigest()


class AuthStore:
    def __init__(self, path=":memory:", session_ttl=8 * 60 * 60):
        if not 60 <= session_ttl <= 24 * 60 * 60:
            raise ValueError("session lifetime must be between 60 and 86400 seconds")
        self.session_ttl = session_ttl
        if str(path) != ":memory:":
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        if str(path) != ":memory:":
            os.chmod(path, 0o600)
        self.lock = threading.RLock()
        self._failures = {}
        # Unknown accounts still perform the same password-hash work.
        self._dummy_hash = password_hash(secrets.token_urlsafe(32))
        with self.db:
            self.db.execute("create table if not exists users(username text primary key, password_hash text not null, role text not null, enabled integer not null default 1)")
            self.db.execute("create table if not exists sessions(token_hash text primary key, username text not null, expires_at real not null)")

    @classmethod
    def from_env(cls):
        return cls(os.environ.get("ORBIT_AUTH_DB", str(ROOT / "data" / "auth.db")))

    def add_user(self, username, password, role):
        if not _USERNAME.fullmatch(username) or role not in PERMISSIONS:
            raise ValueError("invalid username or role")
        if not 12 <= len(password) <= 1024:
            raise ValueError("password must contain 12 to 1024 characters")
        encoded = password_hash(password)
        with self.lock, self.db:
            self.db.execute("insert into users(username,password_hash,role) values(?,?,?)", (username, encoded, role))

    def set_role(self, username, role):
        if role not in PERMISSIONS:
            raise ValueError("invalid role")
        with self.lock, self.db:
            if self.db.execute("update users set role=? where username=?", (role, username)).rowcount != 1:
                raise ValueError("user not found")

    def disable_user(self, username):
        with self.lock, self.db:
            if self.db.execute("update users set enabled=0 where username=?", (username,)).rowcount != 1:
                raise ValueError("user not found")
            self.db.execute("delete from sessions where username=?", (username,))

    def reset_password(self, username, password):
        if not 12 <= len(password) <= 1024:
            raise ValueError("password must contain 12 to 1024 characters")
        encoded = password_hash(password)
        with self.lock, self.db:
            if self.db.execute("update users set password_hash=? where username=?", (encoded, username)).rowcount != 1:
                raise ValueError("user not found")
            self.db.execute("delete from sessions where username=?", (username,))

    def login(self, username, password, client="local"):
        with self.lock:
            now = time.monotonic()
            self._failures = {key: deque(t for t in failures if t > now - 60)
                              for key, failures in self._failures.items() if failures and failures[-1] > now - 60}
            failures = self._failures.get(client, deque())
            if len(failures) >= 5 or (client not in self._failures and len(self._failures) >= 1024):
                raise LoginRateLimited()
            row = self.db.execute("select password_hash,role,enabled from users where username=?", (username,)).fetchone()
            valid = password_matches(password, row[0] if row else self._dummy_hash)
            if not valid or row is None or not row[2] or row[1] not in PERMISSIONS:
                failures.append(now)
                self._failures[client] = failures
                raise InvalidCredentials()
            self._failures.pop(client, None)
            token = secrets.token_urlsafe(32)
            with self.db:
                self.db.execute("delete from sessions where expires_at<=?", (time.time(),))
                self.db.execute("insert into sessions values(?,?,?)", (token_hash(token), username, time.time() + self.session_ttl))
            return token, User(username, row[1])

    def authenticate(self, token):
        if not token or len(token) > 256:
            raise InvalidCredentials()
        with self.lock:
            row = self.db.execute("select u.username,u.role from sessions s join users u on u.username=s.username "
                                  "where s.token_hash=? and s.expires_at>? and u.enabled=1", (token_hash(token), time.time())).fetchone()
        if row is None or row[1] not in PERMISSIONS:
            raise InvalidCredentials()
        return User(*row)

    def logout(self, token):
        with self.lock, self.db:
            self.db.execute("delete from sessions where token_hash=?", (token_hash(token),))

    def close(self):
        with self.lock:
            self.db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(os.environ.get("ORBIT_AUTH_DB", ROOT / "data" / "auth.db")))
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("add-user", "set-role", "disable-user", "reset-password"):
        command = commands.add_parser(name)
        command.add_argument("username")
        if name in ("add-user", "set-role"):
            command.add_argument("--role", choices=PERMISSIONS, required=True)
    args = parser.parse_args()
    auth = AuthStore(args.db)
    try:
        if args.command in ("add-user", "reset-password"):
            password = getpass("Password (at least 12 characters): ")
            if password != getpass("Confirm password: "):
                raise ValueError("passwords do not match")
            if args.command == "add-user":
                auth.add_user(args.username, password, args.role)
            else:
                auth.reset_password(args.username, password)
        elif args.command == "set-role":
            auth.set_role(args.username, args.role)
        else:
            auth.disable_user(args.username)
        print(f"{args.command} completed for {args.username}")
    except (ValueError, sqlite3.IntegrityError) as e:
        parser.exit(1, f"{e}\n")
    finally:
        auth.close()


if __name__ == "__main__":
    main()
