"""Database connection layer. Config-driven, reads password from env or .env file."""

import os
import psycopg2


def load_env(env_path):
    """Load key=value pairs from a .env file."""
    env = {}
    try:
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, _, val = line.partition("=")
                    env[key.strip()] = val.strip()
    except FileNotFoundError:
        pass
    return env


def get_connection(config):
    """Create a psycopg2 connection from config dict."""
    env_path = config.get("env_path", "")
    file_env = load_env(env_path) if env_path else {}

    db = config["database"]
    password_key = db.get("password_env", "POSTGRES_PASSWORD")
    password = os.environ.get(password_key) or file_env.get(password_key)

    return psycopg2.connect(
        host=db["host"],
        port=db["port"],
        dbname=db["dbname"],
        user=db["user"],
        password=password,
    )
