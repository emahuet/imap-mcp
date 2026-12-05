"""Multi-account IMAP configuration loading.

The configuration comes from a YAML file (`config.yaml`). Passwords are never
stored in the YAML: they are read from environment variables whose names are
given by `password_env`. `.env` is loaded automatically.
"""

import os
from dataclasses import dataclass
from pathlib import Path

import yaml
from dotenv import load_dotenv


@dataclass(frozen=True)
class AccountConfig:
    """Resolved settings of one IMAP account (password already read from the env)."""

    name: str
    host: str
    port: int
    username: str
    password: str
    ssl: bool


@dataclass(frozen=True)
class Defaults:
    """Default values applied when an MCP call does not pass them."""

    folder: str
    fetch_limit: int
    headers_only: bool


class Config:
    """Typed view of the configuration: accounts dict plus global defaults."""

    def __init__(self, accounts: dict[str, AccountConfig], defaults: Defaults):
        self.accounts = accounts
        self.defaults = defaults

    def get_account(self, name: str) -> AccountConfig:
        """Return the configuration of an account by its short identifier.

        Args:
            name: Account key in config.yaml (e.g. personal, work).

        Raises:
            ValueError: If the name matches no configured account.
        """
        if name not in self.accounts:
            available = ", ".join(sorted(self.accounts.keys()))
            raise ValueError(
                f"Account '{name}' not found. Available accounts: {available}"
            )
        return self.accounts[name]

    def account_names(self) -> list[str]:
        """Sorted list of the configured account identifiers."""
        return sorted(self.accounts.keys())


def load_config(config_path: Path | None = None) -> Config:
    """Load config.yaml and resolve the passwords from environment variables.

    Also loads `.env` if it exists, before reading `os.environ`.

    Args:
        config_path: Path to the YAML file. Defaults to `config.yaml` in the
            directory of this module.

    Raises:
        FileNotFoundError: If the configuration file does not exist.
        ValueError: If an environment variable named by `password_env` is
            missing or empty.
    """
    load_dotenv(Path(__file__).parent / ".env")

    if config_path is None:
        config_path = Path(__file__).parent / "config.yaml"

    if not config_path.exists():
        raise FileNotFoundError(
            f"Configuration file not found: {config_path}. "
            f"Copy config.yaml.example to config.yaml."
        )

    with open(config_path) as f:
        raw = yaml.safe_load(f)

    accounts: dict[str, AccountConfig] = {}
    for name, cfg in (raw.get("accounts") or {}).items():
        env_var = cfg["password_env"]
        password = os.environ.get(env_var, "")
        if not password:
            raise ValueError(
                f"Environment variable '{env_var}' is empty for account '{name}'. "
                f"Set it in .env or in the shell."
            )
        accounts[name] = AccountConfig(
            name=name,
            host=cfg["host"],
            port=int(cfg.get("port", 993)),
            username=cfg["username"],
            password=password,
            ssl=bool(cfg.get("ssl", True)),
        )

    d = raw.get("defaults") or {}
    defaults = Defaults(
        folder=d.get("folder", "INBOX"),
        fetch_limit=int(d.get("fetch_limit", 20)),
        headers_only=bool(d.get("headers_only", True)),
    )

    return Config(accounts=accounts, defaults=defaults)
