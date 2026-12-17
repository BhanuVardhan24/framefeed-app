import os

from argon2 import PasswordHasher

from .core import db

with db() as c:
    c.execute("""
    CREATE TABLE IF NOT EXISTS users(name text primary key,pw text not null);
    CREATE TABLE IF NOT EXISTS items(
      id uuid primary key, author text references users, kind text not null,
      body text not null, state text not null, version text,
      created timestamptz default now(), attempts int default 0);
    CREATE INDEX IF NOT EXISTS timeline ON items(state,created DESC);
    CREATE TABLE IF NOT EXISTS likes(
      item uuid references items on delete cascade, username text references users,primary key(item,username));
    CREATE TABLE IF NOT EXISTS comments(
      id bigserial primary key,item uuid references items on delete cascade,username text references users,body text);
    CREATE TABLE IF NOT EXISTS revision(id int primary key, rev bigint);
    INSERT INTO revision VALUES (1,0) ON CONFLICT DO NOTHING;
    """)
    for name in ["bhanu", "maya", "arjun"] if os.getenv("DEMO_PASS") else []:
        c.execute(
            "INSERT INTO users VALUES (%s,%s) ON CONFLICT DO NOTHING",
            (name, PasswordHasher().hash(os.environ["DEMO_PASS"])),
        )
