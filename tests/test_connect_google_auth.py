"""Google auth: env token, ADC refresh, service account (optional crypto), token cache safety,
device flow polling, loopback login. No network: respx. No real credentials: shapes only."""
import base64
import hashlib
import io
import json
import os
import stat
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx
from omnirank.connect import google_auth as ga
from omnirank.connect import secrets
from omnirank.connect.constants import (
    DEVICE_CODE_ENDPOINT,
    SCOPE_GSC_READONLY,
    SCOPE_GSC_WRITE,
    TOKEN_ENDPOINT,
)


@pytest.fixture(autouse=True)
def _no_network():
    """Every request must be mocked: an unmocked one raises instead of leaving the machine."""
    with respx.mock(assert_all_called=False):
        yield

ACCESS = "ya29.a0AfB_byC3kLmN0pQrStUvWxYz-1234567890_abcdefghijKLMNOPQRS"
ACCESS2 = "ya29.a0SecondTokenAbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
REFRESH = "1//0gAbCdEfGhIjKlMnOpQrStUvWxYzAbCdEfGhIjKlMnOp-qrs_tuv"
CLIENT_SECRET = "GOCSPX" "-AbCdEfGhIjKlMnOpQrStUvWxYz12"
CLIENT_ID = "1234567890-abc.apps." "googleusercontent.com"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A fake HOME outside any git tree, a separate project dir, no Google env vars."""
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    (project / ".git").mkdir()
    monkeypatch.setenv("HOME", str(home))
    for var in ("XDG_CONFIG_HOME", "OMNIRANK_CONFIG_DIR", "GOOGLE_APPLICATION_CREDENTIALS",
                "OMNIRANK_GOOGLE_ACCESS_TOKEN", "OMNIRANK_GOOGLE_OAUTH_CLIENT",
                "OMNIRANK_USE_KEYCHAIN"):
        monkeypatch.delenv(var, raising=False)
    secrets.forget_secrets()
    with respx.mock(assert_all_called=False):          # nothing unmocked reaches the network
        yield {"home": home, "project": project, "tmp": tmp_path}
    secrets.forget_secrets()


def write_json(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    os.chmod(path, mode)
    return path


def client_file(env):
    return write_json(env["home"] / "secrets" / "client.json", {"installed": {
        "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
        "redirect_uris": ["http://localhost"]}})


def token_ok(token=ACCESS, expires=3600, **extra):
    return httpx.Response(200, json={"access_token": token, "expires_in": expires,
                                     "token_type": "Bearer", **extra})


# --- resolution -------------------------------------------------------------------------------

def test_no_credentials_names_every_source_without_values(env):
    with pytest.raises(ga.NoCredentials) as exc:
        ga.resolve_token_source([SCOPE_GSC_READONLY], project_root=env["project"])
    msg = str(exc.value)
    for name in ("OMNIRANK_GOOGLE_ACCESS_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS",
                 "connect gsc login"):
        assert name in msg


def test_env_access_token_is_used_and_registered_for_redaction(env, monkeypatch):
    monkeypatch.setenv("OMNIRANK_GOOGLE_ACCESS_TOKEN", "opaque-token-value-123")
    src = ga.resolve_token_source([SCOPE_GSC_READONLY], project_root=env["project"])
    assert src.token() == "opaque-token-value-123"
    assert src.name == "env:OMNIRANK_GOOGLE_ACCESS_TOKEN"
    assert "opaque-token-value-123" not in secrets.redact("x opaque-token-value-123 y")


@respx.mock
def test_adc_authorized_user_refreshes_once_then_again_after_expiry(env, monkeypatch):
    adc = write_json(env["home"] / "adc.json", {
        "type": "authorized_user", "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
        "refresh_token": REFRESH})
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(adc))
    route = respx.post(TOKEN_ENDPOINT).mock(side_effect=[token_ok(ACCESS, 3600),
                                                         token_ok(ACCESS2, 3600)])
    clock = [1000.0]
    src = ga.resolve_token_source([SCOPE_GSC_READONLY], project_root=env["project"],
                                  now=lambda: clock[0])
    assert src.token() == ACCESS
    assert src.token() == ACCESS
    assert route.call_count == 1
    form = parse_qs(route.calls[0].request.content.decode())
    assert form["grant_type"] == ["refresh_token"]
    assert form["refresh_token"] == [REFRESH] and form["client_id"] == [CLIENT_ID]
    clock[0] += 3600 - 30            # inside the 60 s safety margin -> refresh
    assert src.token() == ACCESS2
    assert route.call_count == 2


def test_credential_file_inside_the_project_is_refused(env, monkeypatch):
    adc = write_json(env["project"] / "sa.json", {
        "type": "authorized_user", "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
        "refresh_token": REFRESH})
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(adc))
    with pytest.raises(ga.AuthError, match="inside the project"):
        ga.resolve_token_source([SCOPE_GSC_READONLY], project_root=env["project"])


def test_credential_file_symlinked_from_outside_into_the_project_is_refused(env, monkeypatch):
    real = write_json(env["project"] / "real.json", {"type": "authorized_user"})
    link = env["home"] / "link.json"
    os.symlink(real, link)
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(link))
    with pytest.raises(ga.AuthError, match="inside the project"):
        ga.resolve_token_source([SCOPE_GSC_READONLY], project_root=env["project"])


@pytest.mark.parametrize("content", ["not json", "[1,2]", '{"type": "weird"}',
                                     '{"type": "authorized_user"}', "x" * 2_000_000])
def test_malformed_credential_files_are_refused_without_echo(env, monkeypatch, content):
    path = env["home"] / "bad.json"
    path.write_text(content)
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(path))
    with pytest.raises(ga.AuthError) as exc:
        ga.resolve_token_source([SCOPE_GSC_READONLY], project_root=env["project"])
    assert "xxxxxxxxxx" not in str(exc.value)


def test_service_account_without_cryptography_says_so(env, monkeypatch):
    sa = write_json(env["home"] / "sa.json", {
        "type": "service_account", "client_email": "omni@p.iam.gserviceaccount.com",
        "private_key": "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n",
        "token_uri": TOKEN_ENDPOINT})
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(sa))
    monkeypatch.setattr(ga, "_load_rs256_signer", lambda: None)
    src = ga.resolve_token_source([SCOPE_GSC_READONLY], project_root=env["project"])
    with pytest.raises(ga.AuthError) as exc:
        src.token()
    assert "service-account auth needs the optional `cryptography` package" in str(exc.value)
    assert "AAAA" not in str(exc.value)


@respx.mock
def test_service_account_jwt_assertion_with_an_injected_signer(env, monkeypatch):
    sa = write_json(env["home"] / "sa.json", {
        "type": "service_account", "client_email": "omni@p.iam.gserviceaccount.com",
        "private_key": "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n"})
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(sa))
    signed = []

    def signer(pem, data):
        signed.append((pem, data))
        return b"signature-bytes"

    monkeypatch.setattr(ga, "_load_rs256_signer", lambda: signer)
    route = respx.post(TOKEN_ENDPOINT).mock(return_value=token_ok())
    src = ga.resolve_token_source([SCOPE_GSC_READONLY], project_root=env["project"],
                                  now=lambda: 1_700_000_000.0)
    assert src.token() == ACCESS
    form = parse_qs(route.calls[0].request.content.decode())
    assert form["grant_type"] == ["urn:ietf:params:oauth:grant-type:jwt-bearer"]
    header_b64, claims_b64, sig_b64 = form["assertion"][0].split(".")

    def dec(part):
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))

    assert dec(header_b64) == {"alg": "RS256", "typ": "JWT"}
    claims = dec(claims_b64)
    assert claims == {"iss": "omni@p.iam.gserviceaccount.com", "scope": SCOPE_GSC_READONLY,
                      "aud": TOKEN_ENDPOINT, "iat": 1_700_000_000, "exp": 1_700_003_600}
    assert signed[0][1] == f"{header_b64}.{claims_b64}".encode()
    assert base64.urlsafe_b64decode(sig_b64 + "==") == b"signature-bytes"


@respx.mock
def test_token_endpoint_error_is_explained_and_redacted(env, monkeypatch):
    adc = write_json(env["home"] / "adc.json", {
        "type": "authorized_user", "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
        "refresh_token": REFRESH})
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(adc))
    respx.post(TOKEN_ENDPOINT).mock(return_value=httpx.Response(400, json={
        "error": "invalid_grant", "error_description": f"Token {REFRESH} expired or revoked."}))
    src = ga.resolve_token_source([SCOPE_GSC_READONLY], project_root=env["project"])
    with pytest.raises(ga.AuthError) as exc:
        src.token()
    assert "invalid_grant" in str(exc.value)
    assert REFRESH not in str(exc.value) and CLIENT_SECRET not in str(exc.value)


@respx.mock
@pytest.mark.parametrize("resp", [
    httpx.Response(200, text="<html>hi</html>", headers={"Content-Type": "text/html"}),
    httpx.Response(200, json={"token_type": "Bearer"}),
    httpx.Response(200, json={"access_token": 123, "expires_in": 3600}),
    httpx.Response(200, json={"access_token": ACCESS, "expires_in": "soon"}),
    httpx.Response(502, text="Bad gateway"),
])
def test_hostile_token_endpoint_responses_fail_closed(env, monkeypatch, resp):
    adc = write_json(env["home"] / "adc.json", {
        "type": "authorized_user", "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
        "refresh_token": REFRESH})
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(adc))
    respx.post(TOKEN_ENDPOINT).mock(return_value=resp)
    src = ga.resolve_token_source([SCOPE_GSC_READONLY], project_root=env["project"])
    with pytest.raises(ga.AuthError):
        src.token()


# --- token cache ---------------------------------------------------------------------------------

def test_cache_lives_under_xdg_style_config_and_is_0600(env):
    cache = ga.TokenCache(project_root=env["project"])
    assert cache.path == env["home"] / ".config" / "omnirank" / "google-oauth.json"
    cache.save({"refresh_token": REFRESH, "client_file": "/x", "scopes": [SCOPE_GSC_READONLY]})
    assert stat.S_IMODE(cache.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(cache.path.parent.stat().st_mode) == 0o700
    assert cache.load()["refresh_token"] == REFRESH


def test_cache_dir_override_env(env, monkeypatch):
    monkeypatch.setenv("OMNIRANK_CONFIG_DIR", str(env["tmp"] / "cfg"))
    assert ga.TokenCache(project_root=env["project"]).path == env["tmp"] / "cfg" / \
        "google-oauth.json"


def test_cache_inside_the_project_tree_is_refused(env, monkeypatch):
    monkeypatch.setenv("OMNIRANK_CONFIG_DIR", str(env["project"] / ".cfg"))
    cache = ga.TokenCache(project_root=env["project"])
    with pytest.raises(ga.AuthError, match="inside the project"):
        cache.save({"refresh_token": REFRESH})
    assert not (env["project"] / ".cfg").exists()


def test_cache_symlinked_into_the_project_is_refused(env, monkeypatch):
    target = env["project"] / "hidden"
    target.mkdir()
    os.symlink(target, env["home"] / "cfglink")
    monkeypatch.setenv("OMNIRANK_CONFIG_DIR", str(env["home"] / "cfglink"))
    with pytest.raises(ga.AuthError, match="inside the project"):
        ga.TokenCache(project_root=env["project"]).save({"refresh_token": REFRESH})
    assert list(target.iterdir()) == []


def test_cache_inside_any_git_work_tree_is_refused(env, monkeypatch):
    other_repo = env["tmp"] / "dotfiles"
    (other_repo / ".git").mkdir(parents=True)
    monkeypatch.setenv("OMNIRANK_CONFIG_DIR", str(other_repo / "omnirank"))
    with pytest.raises(ga.AuthError, match="git work tree"):
        ga.TokenCache(project_root=env["project"]).save({"refresh_token": REFRESH})


def test_group_or_world_readable_cache_is_refused_on_load(env):
    cache = ga.TokenCache(project_root=env["project"])
    cache.save({"refresh_token": REFRESH})
    os.chmod(cache.path, 0o644)
    with pytest.raises(ga.AuthError, match="chmod 600"):
        cache.load()


def test_corrupt_cache_is_an_error_without_echo(env):
    cache = ga.TokenCache(project_root=env["project"])
    cache.save({"refresh_token": REFRESH})
    cache.path.write_text("garbage " + REFRESH)
    with pytest.raises(ga.AuthError) as exc:
        cache.load()
    assert REFRESH not in str(exc.value)


def test_missing_cache_loads_as_none_and_delete_is_idempotent(env):
    cache = ga.TokenCache(project_root=env["project"])
    assert cache.load() is None
    assert cache.delete() is False
    cache.save({"refresh_token": REFRESH})
    assert cache.delete() is True
    assert not cache.path.exists()


@respx.mock
def test_cached_login_refreshes_with_the_client_file(env):
    cf = client_file(env)
    ga.TokenCache(project_root=env["project"]).save(
        {"refresh_token": REFRESH, "client_file": str(cf), "scopes": [SCOPE_GSC_READONLY]})
    route = respx.post(TOKEN_ENDPOINT).mock(return_value=token_ok())
    src = ga.resolve_token_source([SCOPE_GSC_READONLY], project_root=env["project"])
    assert src.token() == ACCESS
    form = parse_qs(route.calls[0].request.content.decode())
    assert form["client_secret"] == [CLIENT_SECRET]


def test_cached_login_without_the_needed_scope_is_refused(env):
    cf = client_file(env)
    ga.TokenCache(project_root=env["project"]).save(
        {"refresh_token": REFRESH, "client_file": str(cf), "scopes": [SCOPE_GSC_READONLY]})
    with pytest.raises(ga.AuthError, match="--write-scope"):
        ga.resolve_token_source([SCOPE_GSC_WRITE], project_root=env["project"])


@respx.mock
def test_keychain_refresh_token_is_opt_in(env, monkeypatch):
    cf = client_file(env)
    monkeypatch.setenv("OMNIRANK_GOOGLE_OAUTH_CLIENT", str(cf))
    monkeypatch.setattr(secrets, "keychain_get", lambda service, account: REFRESH)
    respx.post(TOKEN_ENDPOINT).mock(return_value=token_ok())
    # not opted in: the keychain is not consulted
    with pytest.raises(ga.NoCredentials):
        ga.resolve_token_source([SCOPE_GSC_READONLY], project_root=env["project"])
    monkeypatch.setenv("OMNIRANK_USE_KEYCHAIN", "1")
    src = ga.resolve_token_source([SCOPE_GSC_READONLY], project_root=env["project"])
    assert src.name == "keychain"
    assert src.token() == ACCESS


def test_keychain_get_is_opt_in_and_uses_no_secret_on_argv(monkeypatch):
    calls = []

    class Done:
        returncode = 0
        stdout = REFRESH + "\n"

    def runner(cmd, **kw):
        calls.append(cmd)
        return Done()

    monkeypatch.delenv("OMNIRANK_USE_KEYCHAIN", raising=False)
    assert secrets.keychain_get("omnirank", "google-refresh-token", runner=runner) is None
    assert calls == []
    monkeypatch.setenv("OMNIRANK_USE_KEYCHAIN", "1")
    monkeypatch.setattr(secrets, "keychain_tool", lambda: "security")
    assert secrets.keychain_get("omnirank", "google-refresh-token", runner=runner) == REFRESH
    assert calls[0][:2] == ["security", "find-generic-password"]
    secrets.forget_secrets()


# --- device flow -----------------------------------------------------------------------------

def test_device_flow_refuses_search_console_scopes():
    with pytest.raises(ga.AuthError) as exc:
        ga.device_flow(CLIENT_ID, CLIENT_SECRET, [SCOPE_GSC_READONLY], http=httpx.Client(),
                       sleep=lambda s: None, now=lambda: 0.0, out=io.StringIO())
    assert "device flow" in str(exc.value) and "webmasters" in str(exc.value)


@respx.mock
def test_device_flow_polls_pending_slow_down_then_succeeds():
    respx.post(DEVICE_CODE_ENDPOINT).mock(return_value=httpx.Response(200, json={
        "device_code": "DEVICE-CODE-SECRET-123", "user_code": "ABCD-EFGH",
        "verification_url": "https://www.google.com/device", "expires_in": 1800,
        "interval": 5}))
    token = respx.post(TOKEN_ENDPOINT).mock(side_effect=[
        httpx.Response(428, json={"error": "authorization_pending"}),
        httpx.Response(403, json={"error": "slow_down"}),
        httpx.Response(428, json={"error": "authorization_pending"}),
        httpx.Response(200, json={"access_token": ACCESS, "refresh_token": REFRESH,
                                  "expires_in": 3600})])
    sleeps, clock, out = [], [0.0], io.StringIO()

    def sleep(s):
        sleeps.append(s)
        clock[0] += s

    result = ga.device_flow(CLIENT_ID, CLIENT_SECRET, ["openid"], http=httpx.Client(),
                            sleep=sleep, now=lambda: clock[0], out=out)
    assert result["refresh_token"] == REFRESH
    assert sleeps == [5, 5, 10, 10]
    assert "ABCD-EFGH" in out.getvalue() and "https://www.google.com/device" in out.getvalue()
    assert "DEVICE-CODE-SECRET-123" not in out.getvalue()
    form = parse_qs(token.calls[0].request.content.decode())
    assert form["grant_type"] == ["urn:ietf:params:oauth:grant-type:device_code"]


@respx.mock
@pytest.mark.parametrize("error, match", [("access_denied", "denied"),
                                          ("expired_token", "expired")])
def test_device_flow_stops_on_denial_or_expiry(error, match):
    respx.post(DEVICE_CODE_ENDPOINT).mock(return_value=httpx.Response(200, json={
        "device_code": "d", "user_code": "u", "verification_url": "https://www.google.com/device",
        "expires_in": 1800, "interval": 5}))
    respx.post(TOKEN_ENDPOINT).mock(return_value=httpx.Response(403, json={"error": error}))
    with pytest.raises(ga.AuthError, match=match):
        ga.device_flow(CLIENT_ID, CLIENT_SECRET, ["openid"], http=httpx.Client(),
                       sleep=lambda s: None, now=lambda: 0.0, out=io.StringIO())


@respx.mock
def test_device_flow_gives_up_when_the_code_expires():
    respx.post(DEVICE_CODE_ENDPOINT).mock(return_value=httpx.Response(200, json={
        "device_code": "d", "user_code": "u", "verification_url": "https://www.google.com/device",
        "expires_in": 12, "interval": 5}))
    route = respx.post(TOKEN_ENDPOINT).mock(
        return_value=httpx.Response(428, json={"error": "authorization_pending"}))
    clock = [0.0]

    def sleep(s):
        clock[0] += s

    with pytest.raises(ga.AuthError, match="expired"):
        ga.device_flow(CLIENT_ID, CLIENT_SECRET, ["openid"], http=httpx.Client(),
                       sleep=sleep, now=lambda: clock[0], out=io.StringIO())
    assert route.call_count <= 3


# --- loopback login (Desktop OAuth client) -------------------------------------------------------

@respx.mock
def test_loopback_login_uses_pkce_state_and_caches_refresh_token(env):
    cf = client_file(env)
    seen = {}

    def receive(auth_url, redirect_uri):
        q = parse_qs(urlsplit(auth_url).query)
        seen.update(q)
        seen["redirect_uri_arg"] = redirect_uri
        return {"code": ["4/0AeanS0-auth-code"], "state": q["state"]}

    route = respx.post(TOKEN_ENDPOINT).mock(return_value=token_ok(refresh_token=REFRESH))
    out = io.StringIO()
    path = ga.loopback_login(str(cf), [SCOPE_GSC_READONLY], project_root=env["project"],
                             receive=receive, out=out)
    assert seen["code_challenge_method"] == ["S256"]
    assert seen["access_type"] == ["offline"]
    assert seen["scope"] == [SCOPE_GSC_READONLY]
    assert seen["client_id"] == [CLIENT_ID]
    assert seen["redirect_uri"] == [seen["redirect_uri_arg"]]
    form = parse_qs(route.calls[0].request.content.decode())
    verifier = form["code_verifier"][0]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(
        b"=").decode()
    assert seen["code_challenge"] == [challenge]
    assert form["code"] == ["4/0AeanS0-auth-code"]
    cached = json.loads(path.read_text())
    assert cached["refresh_token"] == REFRESH
    assert cached["scopes"] == [SCOPE_GSC_READONLY]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    printed = out.getvalue()
    assert REFRESH not in printed and "4/0AeanS0-auth-code" not in printed
    assert CLIENT_SECRET not in printed


@respx.mock
def test_loopback_login_refuses_a_state_mismatch(env):
    cf = client_file(env)
    route = respx.post(TOKEN_ENDPOINT).mock(return_value=token_ok(refresh_token=REFRESH))
    with pytest.raises(ga.AuthError, match="state"):
        ga.loopback_login(str(cf), [SCOPE_GSC_READONLY], project_root=env["project"],
                          receive=lambda u, r: {"code": ["c"], "state": ["forged"]},
                          out=io.StringIO())
    assert route.call_count == 0


def test_loopback_login_reports_a_denied_consent(env):
    cf = client_file(env)
    with pytest.raises(ga.AuthError, match="access_denied"):
        ga.loopback_login(str(cf), [SCOPE_GSC_READONLY], project_root=env["project"],
                          receive=lambda u, r: {"error": ["access_denied"]}, out=io.StringIO())


@respx.mock
def test_loopback_login_without_a_refresh_token_fails_closed(env):
    cf = client_file(env)
    respx.post(TOKEN_ENDPOINT).mock(return_value=token_ok())
    with pytest.raises(ga.AuthError, match="refresh token"):
        ga.loopback_login(
            str(cf), [SCOPE_GSC_READONLY], project_root=env["project"],
            receive=lambda u, r: {"code": ["c"], "state": parse_qs(urlsplit(u).query)["state"]},
            out=io.StringIO())
    assert not ga.TokenCache(project_root=env["project"]).path.exists()


def test_web_client_files_are_refused(env):
    path = write_json(env["home"] / "web.json", {"web": {"client_id": CLIENT_ID,
                                                         "client_secret": CLIENT_SECRET}})
    with pytest.raises(ga.AuthError, match="Desktop"):
        ga.load_client_file(str(path), env["project"])


def test_real_loopback_receiver_accepts_one_redirect(env):
    """The stdlib server end to end, when the sandbox allows binding 127.0.0.1."""
    import threading
    try:
        server = ga._LoopbackServer(timeout=5)
    except OSError as exc:
        pytest.skip(f"cannot bind a local port here: {exc}")
    redirect = server.redirect_uri

    def hit():
        # urllib, not httpx: the respx mock patches every httpx client in this process.
        import urllib.request
        urllib.request.urlopen(redirect + "?code=abc&state=xyz", timeout=5).close()

    t = threading.Thread(target=hit)
    t.start()
    params = server.wait()
    t.join()
    assert params["code"] == ["abc"] and params["state"] == ["xyz"]
    assert redirect.startswith("http://127.0.0.1:")
