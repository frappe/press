import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from press.utils.redact import redact_secrets

REDACTED = "[REDACTED]"
MAX_DEPTH = 20


SENSITIVE_KEYS = {
	# auth
	"password",
	"passwd",
	"pwd",
	"secret",
	"token",
	"access_token",
	"refresh_token",
	"auth_token",
	"authorization",
	"bearer_token",
	# api
	"api_key",
	"apikey",
	"api_secret",
	# frappe
	"sid",
	"csrf_token",
	# db
	"db_password",
	"root_password",
	"admin_password",
	"mariadb_root_password",
	"encryption_key",
	# exact names only: as parts they'd match author, passive, compass
	"auth",
	"pass",
	"sessiondata",
	"ic_key",
	# press / infra
	"ssh_private_key",
	"private_key",
	"registry_password",
	"registry_token",
	"docker_password",
	"webhook_secret",
	# cloud
	"aws_secret_access_key",
	"secret_access_key",
	"secret_key",
	# oauth
	"client_secret",
	"jwt_secret",
	# email
	"smtp_password",
}


SENSITIVE_KEY_PARTS = {
	"password",
	"passwd",
	"pwd",
	"secret",
	"token",
	"api_key",
	"apikey",
	"api_secret",
	"public_key",
	"private_key",
	"access_key",
	"encryption_key",
	"authorization_code",
	"webhook_url",
	"signing_key",
	"passphrase",
	"credential",
	"privkey",
	"master_key",
	"session_key",
	"client_key",
	"tls_key",
	"ssh_key",
	"deploy_key",
	"license_key",
	"consumer_key",
	"pass_key",
	"outgoing_pass",
	"service_account",
	"csrf",
	"sid",
}


CONFIG_SECRET_NAMES = "|".join(
	(
		"password",
		"passwd",
		"pwd",
		"secret",
		"token",
		"api_?key",
		"sid",
		"csrf_token",
		"db_password",
		"root_password",
		"admin_password",
		"secret_access_key",
		"private_key",
		"encryption_key",
		"authorization_code",
		"webhook_url",
		"signing_key",
		"passphrase",
		"credentials?",
		"privkey",
		"master_key",
		"session_key",
		"client_key",
		"tls_key",
		"ssh_key",
		"deploy_key",
		"license_key",
		"consumer_key",
		"pass_key",
		"outgoing_pass",
		"ic_key",
		"sessiondata",
		"service_account\\w*",
		"(?<![A-Za-z])auth",
		"(?<![A-Za-z])pass(?![A-Za-z])",
	)
)


@dataclass(frozen=True)
class RedactionPattern:
	pattern: re.Pattern
	keep_prefix: bool


PATTERNS = [
	# Authorization: Bearer xxx, also inside JSON: "Authorization": "token key:secret"
	RedactionPattern(
		re.compile(r"""(Authorization["']?\s*[:=]\s*["']?[\w-]+\s+)[^\s"',}]+""", re.IGNORECASE),
		keep_prefix=True,
	),
	# Bearer xxx
	RedactionPattern(
		re.compile(r"(bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
		keep_prefix=True,
	),
	# URL params
	RedactionPattern(
		re.compile(
			r"([?&](?:token|api_?key|secret|password|passwd|pwd|sid|csrf_token)=)[^&\s\"']+",
			re.IGNORECASE,
		),
		keep_prefix=True,
	),
	# JSON / config values, and Python dicts as printed in a traceback: 'db_password': '...'
	RedactionPattern(
		re.compile(
			rf"""(["']?(?:{CONFIG_SECRET_NAMES})["']?\s*[":=]\s*)["']?[^"'}}\s,\n]+""",
			re.IGNORECASE,
		),
		keep_prefix=True,
	),
	# DB URLs
	RedactionPattern(
		re.compile(
			r"((?:mysql|postgresql|postgres|mariadb|mongodb|redis)://[^:@\s]+:)[^@\s]+",
			re.IGNORECASE,
		),
		keep_prefix=True,
	),
	# redis://:password@
	RedactionPattern(
		re.compile(
			r"((?:redis|rediss)://:)[^@]+",
			re.IGNORECASE,
		),
		keep_prefix=True,
	),
	# HTTP/HTTPS URLs with userinfo credentials
	RedactionPattern(
		re.compile(
			r"(https?://[^:@\s]+:)[^@\s]+(?=@)",
			re.IGNORECASE,
		),
		keep_prefix=True,
	),
	# A value after its quoted name, as in set_value(..., "db_password", "...") in a console log
	RedactionPattern(
		re.compile(
			r"""(["'][\w.\-]*(?:password|passwd|pwd|secret|token|api_?key|private_key)[\w.\-]*["']\s*,\s*["'])[^"'\n]+""",
			re.IGNORECASE,
		),
		keep_prefix=True,
	),
	# Cookie header
	RedactionPattern(
		re.compile(r"(Cookie:\s*).+", re.IGNORECASE),
		keep_prefix=True,
	),
	# sid cookie
	RedactionPattern(
		re.compile(r"(sid=)[^;\"'\s]+", re.IGNORECASE),
		keep_prefix=True,
	),
	# JWT
	RedactionPattern(
		re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9._-]+\.[A-Za-z0-9._-]+\b"),
		keep_prefix=False,
	),
	# MariaDB users: CREATE USER ... IDENTIFIED BY 'password'
	RedactionPattern(
		re.compile(r"""(IDENTIFIED\s+BY\s+(?:PASSWORD\s+)?)(?:'[^']*'|"[^"]*")""", re.IGNORECASE),
		keep_prefix=True,
	),
	# curl -u user:password
	RedactionPattern(
		re.compile(r"(\s(?:-u|--user)\s+[^\s:]+:)\S+"),
		keep_prefix=True,
	),
	# Webhook URLs carry their secret in the path
	RedactionPattern(
		re.compile(
			r"(https://(?:hooks\.slack\.com/services|(?:discord|discordapp)\.com/api/webhooks)/)[\w/-]+"
		),
		keep_prefix=True,
	),
	# SSH/private keys, PKCS#8 keys with no word before PRIVATE included
	RedactionPattern(
		re.compile(
			r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",  # pragma: allowlist secret
			re.DOTALL,
		),
		keep_prefix=False,
	),
]


def redact(value: Any, depth: int = 0) -> Any:
	"""
	Recursively redact secrets from logs, configs and tool output.

	This function is intentionally strict and has no bypass/options.
	Use this before sending any tool output or context to an LLM or to a human.
	"""

	if depth > MAX_DEPTH:
		return REDACTED

	if isinstance(value, str):
		return _redact_string(value)

	if isinstance(value, bytes):
		return REDACTED

	if isinstance(value, dict):
		return {
			key: REDACTED if _is_sensitive_key(key) and item is not None else redact(item, depth=depth + 1)
			for key, item in value.items()
		}

	if isinstance(value, list):
		return [redact(item, depth=depth + 1) for item in value]

	if isinstance(value, tuple):
		return tuple(redact(item, depth=depth + 1) for item in value)

	if isinstance(value, set):
		return {redact(item, depth=depth + 1) for item in value}

	return value


def _normalize_key(key: str) -> str:
	return key.strip().lower().replace("-", "_").replace(" ", "_").replace(".", "_")


def _is_sensitive_key(key: Any) -> bool:
	if not isinstance(key, str):
		return False

	normalized = _normalize_key(key)

	if normalized in SENSITIVE_KEYS:
		return True

	return any(part in normalized for part in SENSITIVE_KEY_PARTS)


# A quoted string with no spaces, checked on its own, since text around it hides it from the check below
QUOTED_PATTERN = re.compile(r"""(["'])([^"'\s]{16,})\1""")
TOKEN_LIKE_PATTERN = re.compile(r"^[A-Za-z0-9_\-+=./@$!%*#?&]+$")


def _looks_like_secret(value: str) -> bool:
	value = value.strip()

	if len(value) < 16:
		return False

	if " " in value:
		return False

	if not TOKEN_LIKE_PATTERN.match(value):
		return False

	# avoid normal paths / URLs
	if value.count("/") > 3:
		return False

	# avoid boring repeated strings
	if len(set(value)) < 6:
		return False

	# count shannon entropy
	counter = Counter(value)
	length = len(value)

	entropy = -sum((count / length) * math.log2(count / length) for count in counter.values())
	return entropy >= 4.8


def _redact_string(value: str) -> str:
	# The dashboard's job output masker also knows CLI flags such as `-p<password>`
	value = redact_secrets(value)
	for item in PATTERNS:

		def replace(match):
			if item.keep_prefix:
				return f"{match.group(1)}{REDACTED}"

			return REDACTED

		value = item.pattern.sub(replace, value)

	value = QUOTED_PATTERN.sub(_redact_quoted, value)
	if _looks_like_secret(value):
		return REDACTED

	return value


def _redact_quoted(match: re.Match) -> str:
	quote, text = match.groups()
	return f"{quote}{REDACTED}{quote}" if _looks_like_secret(text) else match.group(0)
