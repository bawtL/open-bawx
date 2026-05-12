"""Query-time embedding via Voyage API. Config-driven."""

import os
import voyageai

from core.db import load_env

_client = None


def get_client(config):
    global _client
    if _client is None:
        env_path = config.get("env_path", "")
        file_env = load_env(env_path) if env_path else {}

        voyage_cfg = config["voyage"]
        api_key_env = voyage_cfg.get("api_key_env", "VOYAGE_API_KEY")
        api_key = os.environ.get(api_key_env) or file_env.get(api_key_env)
        _client = voyageai.Client(api_key=api_key)
    return _client


def embed_query(query, config):
    """Embed a search query string. Returns a list of floats."""
    client = get_client(config)
    model = config["voyage"]["model"]
    result = client.embed([query], model=model, input_type="query")
    return result.embeddings[0]
