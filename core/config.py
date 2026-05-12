"""Configuration loader."""
import os
import yaml


def load_config():
    config_path = os.environ.get(
        "COGNITIVE_CORE_CONFIG",
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.yaml")
    )
    with open(config_path) as f:
        return yaml.safe_load(f)
