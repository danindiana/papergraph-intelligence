"""Configuration and credential management for PaperGraph Intelligence Service."""

from __future__ import annotations

import logging
import os
import secrets
import socket
import stat
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("pgis.config")

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8787
DEFAULT_NEO4J_URI = "bolt://localhost:7687"
DEFAULT_NEO4J_USER = "neo4j"
DEFAULT_DB_PATH = Path("/mnt/nvme_staging/paper_processor_data/papers.db")
DEFAULT_CONSOLIDATION_DB_PATH = Path(
    "/mnt/nvme_staging/paper_processor_data/consolidation.db"
)
DEFAULT_TOKEN_PATH = Path.home() / ".config" / "paper_processor" / "pgis.token"
DEFAULT_PID_PATH = Path.home() / ".config" / "paper_processor" / "pgis.pid"
DEFAULT_LOG_PATH = Path.home() / ".config" / "paper_processor" / "pgis.log"

MIN_RECOMMENDED_TOKEN_LEN = 24
SUPPORTED_TOKEN_BUDGETS = (512, 1024, 2048, 4096, 8192, 16384)


DEFAULT_HERMES_CONNECT_TIMEOUT = 15
DEFAULT_HERMES_TIMEOUT = 120


def render_hermes_config_yaml(
    mcp_url: str,
    *,
    connect_timeout: int = DEFAULT_HERMES_CONNECT_TIMEOUT,
    timeout: int = DEFAULT_HERMES_TIMEOUT,
) -> str:
    """Single source of truth for the Hermes ~/.hermes/config.yaml papergraph snippet."""
    return (
        "mcp_servers:\n"
        "  papergraph:\n"
        f"    url: {mcp_url}\n"
        "    headers:\n"
        '      Authorization: "Bearer ${PGIS_API_TOKEN}"\n'
        f"    connect_timeout: {connect_timeout}\n"
        f"    timeout: {timeout}\n"
        "    enabled: true\n"
    )


def detect_lan_ip() -> str:
    """Return the primary non-loopback LAN IPv4 address if available."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        host_ip = socket.gethostbyname(socket.gethostname())
        if host_ip and not host_ip.startswith("127."):
            return host_ip
    except OSError:
        pass
    return "127.0.0.1"


def _warn_low_entropy_token(token: str, source: str) -> None:
    if len(token) < MIN_RECOMMENDED_TOKEN_LEN:
        logger.warning(
            "PGIS token from %s is only %d characters (recommended minimum: %d). "
            "Use a high-entropy token (e.g., generated via secrets.token_urlsafe(32)).",
            source,
            len(token),
            MIN_RECOMMENDED_TOKEN_LEN,
        )


def _enforce_token_file_mode(token_path: Path) -> None:
    """Re-assert 0600 permissions on an existing token file and warn if tightened."""
    try:
        mode = stat.S_IMODE(token_path.stat().st_mode)
        if mode & 0o077:
            logger.warning(
                "Token file %s had overly permissive mode %04o; tightening to 0600.",
                token_path,
                mode,
            )
            os.chmod(token_path, 0o600)
    except OSError as exc:
        logger.warning("Could not verify permissions on %s: %s", token_path, exc)


def load_or_create_token(token_path: Path = DEFAULT_TOKEN_PATH) -> str:
    """Load PGIS API token from env or token file, generating one with 0600 perms if absent."""
    env_token = os.environ.get("PGIS_API_TOKEN", "").strip()
    if env_token:
        _warn_low_entropy_token(env_token, "PGIS_API_TOKEN")
        return env_token

    token_path = Path(token_path).expanduser()
    if token_path.exists():
        _enforce_token_file_mode(token_path)
        existing = token_path.read_text(encoding="utf-8").strip()
        if existing:
            _warn_low_entropy_token(existing, str(token_path))
            return existing

    token_path.parent.mkdir(parents=True, exist_ok=True)
    token = f"pgis_{secrets.token_urlsafe(32)}"
    fd = os.open(str(token_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token + "\n")
    except Exception:
        os.close(fd)
        raise
    os.chmod(token_path, 0o600)
    return token


def _load_optional_control_token() -> str | None:
    """Load optional dedicated control-plane token from env or 0600 file."""
    env_tok = os.environ.get("PGIS_CONTROL_TOKEN", "").strip()
    if env_tok:
        _warn_low_entropy_token(env_tok, "PGIS_CONTROL_TOKEN")
        return env_tok
    tok_file = os.environ.get("PGIS_CONTROL_TOKEN_FILE", "").strip()
    if tok_file:
        path = Path(tok_file).expanduser()
        if path.exists():
            _enforce_token_file_mode(path)
            val = path.read_text(encoding="utf-8").strip()
            if val:
                _warn_low_entropy_token(val, str(path))
                return val
    return None


@dataclass(frozen=True)
class PGISConfig:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    neo4j_uri: str = DEFAULT_NEO4J_URI
    neo4j_user: str = DEFAULT_NEO4J_USER
    neo4j_password: str = ""
    db_path: Path = DEFAULT_DB_PATH
    consolidation_db_path: Path = DEFAULT_CONSOLIDATION_DB_PATH
    api_token: str = ""
    control_token: str | None = None
    token_path: Path = DEFAULT_TOKEN_PATH
    ssl_certfile: str | None = None
    ssl_keyfile: str | None = None
    query_timeout_s: float = 8.0
    max_traversal_depth: int = 3
    max_hub_degree: int = 500
    max_results: int = 50
    cache_ttl_s: float = 30.0
    stats_cache_ttl_s: float = 15.0
    ensure_fulltext_indexes: bool = True
    allow_unauthenticated_localhost: bool = False
    readonly: bool = False

    @classmethod
    def from_env(
        cls,
        *,
        host: str | None = None,
        port: int | None = None,
        token: str | None = None,
        control_token: str | None = None,
        db_path: str | Path | None = None,
        consolidation_db_path: str | Path | None = None,
        neo4j_uri: str | None = None,
        neo4j_password: str | None = None,
        ssl_certfile: str | None = None,
        ssl_keyfile: str | None = None,
        ensure_fulltext_indexes: bool | None = None,
        readonly: bool | None = None,
        require_neo4j_password: bool = True,
    ) -> PGISConfig:
        token_path = Path(
            os.environ.get("PGIS_TOKEN_FILE", str(DEFAULT_TOKEN_PATH))
        ).expanduser()
        resolved_token = (token or "").strip() or load_or_create_token(token_path)
        if token:
            _warn_low_entropy_token(resolved_token, "explicit token argument")

        resolved_control_token = (
            control_token.strip()
            if control_token and control_token.strip()
            else _load_optional_control_token()
        )

        resolved_neo4j_pw = (
            neo4j_password
            if neo4j_password is not None
            else os.environ.get("NEO4J_PASSWORD", "")
        ).strip()
        if require_neo4j_password and not resolved_neo4j_pw:
            raise SystemExit(
                "NEO4J_PASSWORD is required (set it in the environment or a 0600 EnvironmentFile)."
            )

        env_db = os.environ.get("PAPER_PROCESSOR_DB", "")
        resolved_db = Path(db_path or env_db or DEFAULT_DB_PATH).expanduser()

        env_cdb = os.environ.get("PAPER_CONSOLIDATOR_DB", "")
        resolved_cdb = Path(
            consolidation_db_path or env_cdb or DEFAULT_CONSOLIDATION_DB_PATH
        ).expanduser()

        def _float_env(name: str, default: float) -> float:
            raw = os.environ.get(name, "").strip()
            if not raw:
                return default
            try:
                return float(raw)
            except ValueError:
                return default

        def _int_env(name: str, default: int) -> int:
            raw = os.environ.get(name, "").strip()
            if not raw:
                return default
            try:
                return int(raw)
            except ValueError:
                return default

        def _bool_env(name: str, default: bool) -> bool:
            raw = os.environ.get(name, "").strip().lower()
            if not raw:
                return default
            return raw in ("1", "true", "yes", "on")

        return cls(
            host=host or os.environ.get("PGIS_HOST", DEFAULT_HOST),
            port=port if port is not None else _int_env("PGIS_PORT", DEFAULT_PORT),
            neo4j_uri=neo4j_uri or os.environ.get("NEO4J_URI", DEFAULT_NEO4J_URI),
            neo4j_user=os.environ.get("NEO4J_USER", DEFAULT_NEO4J_USER),
            neo4j_password=resolved_neo4j_pw,
            db_path=resolved_db,
            consolidation_db_path=resolved_cdb,
            api_token=resolved_token,
            control_token=resolved_control_token,
            token_path=token_path,
            ssl_certfile=ssl_certfile or os.environ.get("PGIS_SSL_CERTFILE") or None,
            ssl_keyfile=ssl_keyfile or os.environ.get("PGIS_SSL_KEYFILE") or None,
            query_timeout_s=max(1.0, _float_env("PGIS_QUERY_TIMEOUT", 8.0)),
            max_traversal_depth=max(1, min(4, _int_env("PGIS_MAX_DEPTH", 3))),
            max_hub_degree=max(20, _int_env("PGIS_MAX_HUB_DEGREE", 500)),
            max_results=max(5, min(100, _int_env("PGIS_MAX_RESULTS", 50))),
            cache_ttl_s=max(0.0, _float_env("PGIS_CACHE_TTL", 30.0)),
            stats_cache_ttl_s=max(2.0, _float_env("PGIS_STATS_CACHE_TTL", 15.0)),
            ensure_fulltext_indexes=(
                ensure_fulltext_indexes
                if ensure_fulltext_indexes is not None
                else _bool_env("PGIS_ENSURE_INDEXES", True)
            ),
            allow_unauthenticated_localhost=_bool_env(
                "PGIS_ALLOW_UNAUTH_LOCALHOST", False
            ),
            readonly=(
                readonly if readonly is not None else _bool_env("PGIS_READONLY", False)
            ),
        )

    @property
    def scheme(self) -> str:
        return "https" if (self.ssl_certfile and self.ssl_keyfile) else "http"

    def endpoint_urls(self) -> dict[str, str]:
        lan_ip = detect_lan_ip()
        return {
            "local_mcp": f"{self.scheme}://127.0.0.1:{self.port}/mcp",
            "lan_mcp": f"{self.scheme}://{lan_ip}:{self.port}/mcp",
            "local_base": f"{self.scheme}://127.0.0.1:{self.port}",
            "lan_base": f"{self.scheme}://{lan_ip}:{self.port}",
            "lan_ip": lan_ip,
        }
