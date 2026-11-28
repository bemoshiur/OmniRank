"""redact(): every log, report, exception and stdout path in `connect` goes through it."""
import time

import pytest
import respx
from omnirank.connect import secrets
from omnirank.connect.secrets import redact


@pytest.fixture(autouse=True)
def _no_network():
    """Every request must be mocked: an unmocked one raises instead of leaving the machine."""
    with respx.mock(assert_all_called=False):
        yield

# Realistic SHAPES, not real values.
ACCESS = "ya29.a0AfB_byC3kLmN0pQrStUvWxYz-1234567890_abcdefghijKLMNOPQRS"
REFRESH = "1//0gAbCdEfGhIjKlMnOpQrStUvWxYzAbCdEfGhIjKlMnOp-qrs_tuv"
API_KEY = "AIzaSyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q"
CLIENT_SECRET = "GOCSPX" "-AbCdEfGhIjKlMnOpQrStUvWxYz12"
JWT = ("eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzYUBwLmlhbS5nc2VydmljZWFjY291bnQu"
       "Y29tIn0.c2lnbmF0dXJlLXNpZ25hdHVyZS1zaWduYXR1cmU")
PEM = ("-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7\n"
       "-----END PRIVATE KEY-----\n")
SECRETS = [ACCESS, REFRESH, API_KEY, CLIENT_SECRET, JWT]


@pytest.mark.parametrize("value", SECRETS)
def test_bare_token_shapes_are_redacted(value):
    out = redact(f"before {value} after")
    assert value not in out
    assert "before" in out and "after" in out
    assert "[REDACTED]" in out


@pytest.mark.parametrize("text, leaked", [
    (f"Authorization: Bearer {ACCESS}", ACCESS),
    ("Authorization: Bearer opaque.Token_value-123", "opaque.Token_value-123"),
    (f"https://x.googleapis.com/v1/r?key={API_KEY}&q=1", API_KEY),
    ("grant_type=refresh_token&client_secret=s3cr3tValue&refresh_token=rt-value", "s3cr3tValue"),
    ("grant_type=refresh_token&client_secret=s3cr3tValue&refresh_token=rt-value", "rt-value"),
    ('{"client_secret": "plainsecret", "client_id": "123.apps"}', "plainsecret"),
    ('{"refresh_token":"abc-def"}', "abc-def"),
    ('{"access_token" : "zzz111"}', "zzz111"),
    ("code=4/0AeanS0abc&state=xyz", "4/0AeanS0abc"),
    ("code_verifier=verifierVALUE123", "verifierVALUE123"),
    ("assertion=" + JWT, JWT),
    (PEM, "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7"),
    ('{"private_key": "-----BEGIN PRIVATE KEY-----\\nABC\\n-----END PRIVATE KEY-----\\n"}', "ABC"),
])
def test_contextual_secrets_are_redacted(text, leaked):
    assert leaked not in redact(text)


def test_non_secret_text_is_untouched():
    text = ("sites/https%3A%2F%2Fexample.com%2F/searchAnalytics/query 200 rows=25000 "
            "keys=['বাংলা কীওয়ার্ড'] client_id=123.apps." "googleusercontent.com")
    assert redact(text) == text


def test_registered_secret_is_redacted_even_without_a_known_shape():
    secrets.register_secret("hunter2-opaque-value")
    try:
        assert "hunter2-opaque-value" not in redact("got hunter2-opaque-value back")
    finally:
        secrets.forget_secrets()


def test_short_registered_values_are_not_registered():
    # registering "a" would shred every message; short values are refused, not registered
    secrets.register_secret("ab")
    assert redact("tab") == "tab"
    secrets.forget_secrets()


def test_redact_handles_non_str_and_is_bounded_on_hostile_input():
    assert redact(None) == "None"
    assert ACCESS not in redact(ValueError(f"boom {ACCESS}"))
    hostile = "Bearer " + "a" * 200_000 + " " + "key=" + "b" * 200_000
    start = time.perf_counter()
    out = redact(hostile)
    assert time.perf_counter() - start < 2.0
    assert "a" * 100 not in out and "b" * 100 not in out


def test_redact_mapping_redacts_by_key_name_recursively():
    data = {"client_id": "123.apps", "client_secret": "abc",
            "nested": [{"refresh_token": "r"}, {"keys": ["q"]}], "token": "t"}
    out = secrets.redact_obj(data)
    assert out["client_secret"] == "[REDACTED]"
    assert out["nested"][0]["refresh_token"] == "[REDACTED]"
    assert out["token"] == "[REDACTED]"
    assert out["client_id"] == "123.apps"
    assert out["nested"][1] == {"keys": ["q"]}
    assert data["client_secret"] == "abc"          # input untouched


@pytest.mark.parametrize("unit", [
    '"client_secret": "' + "x" * 50,
    "-----BEGIN PRIVATE KEY-----" + "y" * 50,
    "Bearer " + "z" * 50 + " ",
    "key=" + "w" * 50 + "&",
    "eyJ" + "a" * 20 + "." + "b" * 20 + "." + "c" * 20 + " ",
    "eyJ" + "a" * 20 + "." + "b" * 20 + " " + "Bearer " + "z" * 30 + " ",   # two parts: not a JWT
])
def test_redact_is_linear_on_many_repeated_unterminated_secrets(unit):
    hostile = unit * 20_000
    start = time.perf_counter()
    out = redact(hostile)
    assert time.perf_counter() - start < 3.0
    assert len(out) < len(hostile)


def test_unterminated_pem_and_json_values_are_still_masked():
    assert "QUJD" not in redact("-----BEGIN RSA PRIVATE KEY-----\nQUJDREVG\n(cut off)")
    assert "half" not in redact('{"refresh_token": "half-a-token')
