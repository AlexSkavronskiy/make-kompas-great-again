"""GitHub и GitLab (A11, `mkga/vcs/remote.py`, `mkga/vcs/credentials.py`) на подставных серверах, без сети.

Вход через браузер по коду (ожидание, «помедленнее», отказ, срок), вход токеном, создание и список репозиториев,
запросы на слияние; ошибки HTTP по-русски; токен только в заголовке Authorization и нигде в тексте ошибок.
"""

import json
import os
import time
import unittest
import uuid

from mkga.vcs import remote
from mkga.vcs.credentials import (GITHUB, GITLAB, Account, FileCredentialStore, MemoryCredentialStore, Secret,
                                  target_name)
from mkga.vcs.remote import (GitHubProvider, GitLabProvider, RemoteError, normalize_web_url, parse_remote_url,
                             repo_slug)
from tests.fake_servers import FakeApi

TOKEN = "gho_SECRET_TOKEN_abcdef0123456789"


class UrlTests(unittest.TestCase):
    def test_parse_remote_url(self):
        ref = parse_remote_url("https://github.com/Owner/Proj.git")
        self.assertEqual((ref.host, ref.path, ref.clone_url), ("github.com", "Owner/Proj",
                                                               "https://github.com/Owner/Proj.git"))
        ref = parse_remote_url("https://git.example.ru:8443/group/sub/project/")
        self.assertEqual((ref.host, ref.path), ("git.example.ru:8443", "group/sub/project"))
        self.assertEqual(parse_remote_url("http://127.0.0.1:5000/a/b").scheme, "http")

    def test_bad_urls_are_refused_with_reason(self):
        cases = {"https://x:TOKEN@github.com/a/b": "логина и пароля", "git@github.com:a/b.git": "ssh",
                 "http://github.com/a/b": "https", "https://github.com/a": "владелец",
                 "https://github.com/a/b?x=1": "«?»", "https://github.com/../b": "владелец"}
        for url, word in cases.items():
            with self.subTest(url=url), self.assertRaises(RemoteError) as err:
                parse_remote_url(url)
            self.assertIn(word, str(err.exception))
            self.assertNotIn("TOKEN", str(err.exception))

    def test_normalize_web_url_and_slug(self):
        self.assertEqual(normalize_web_url("git.Example.ru/"), "https://git.example.ru")
        with self.assertRaises(RemoteError):
            normalize_web_url("http://git.example.ru")
        self.assertEqual(repo_slug("Мой проект: втулки"), "moy-proekt-vtulki")
        self.assertEqual(repo_slug("!!!"), "project")


class CredentialTests(unittest.TestCase):
    def roundtrip(self, store):
        account = Account(kind=GITLAB, host="git.example.ru", login="ivan", web_url="https://git.example.ru",
                          method="device")
        store.save(account, Secret(TOKEN, refresh_token="r1", expires_at=123.0))
        found_account, secret = store.load("GIT.example.ru")
        self.assertEqual(found_account, account)
        self.assertEqual((secret.token, secret.refresh_token, secret.expires_at), (TOKEN, "r1", 123.0))
        self.assertEqual(store.accounts(), [account])
        self.assertIsNone(store.load("github.com"))
        self.assertTrue(store.delete("git.example.ru", "ivan"))
        self.assertIsNone(store.load("git.example.ru"))
        self.assertFalse(store.delete("git.example.ru", "ivan"))

    def test_memory_and_file_stores(self):
        self.roundtrip(MemoryCredentialStore())
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self.roundtrip(FileCredentialStore(os.path.join(tmp, "c.json")))

    def test_quick_account_switch_per_site(self):
        store = MemoryCredentialStore()
        ivan = Account(kind=GITHUB, host="github.com", login="ivan", web_url="https://github.com")
        petr = Account(kind=GITHUB, host="github.com", login="petr", web_url="https://github.com")
        store.save(ivan, Secret("t-ivan"))
        store.save(petr, Secret("t-petr"))                     # новый вход становится основным
        self.assertEqual(store.load("github.com")[1].token, "t-petr")
        store.set_active("github.com", "ivan")
        self.assertEqual(store.load("github.com")[0].login, "ivan")
        self.assertEqual(store.load("github.com")[1].token, "t-ivan")
        self.assertEqual([a.active for a in store.accounts()], [True, False])
        self.assertEqual(store.load("github.com", "petr")[1].token, "t-petr")   # секрет не потерялся

    def test_secret_repr_hides_token(self):
        self.assertNotIn(TOKEN, repr(Secret(TOKEN)))
        self.assertNotIn(TOKEN, str(Secret(TOKEN, "refresh")))
        self.assertTrue(Secret(TOKEN, expires_at=time.time() - 1).expired())
        self.assertFalse(Secret(TOKEN).expired())

    def test_bad_values_refused(self):
        store = MemoryCredentialStore()
        from mkga.vcs.credentials import CredentialError
        for account, secret in ((Account("x", "h", "l", "https://h"), Secret("t")),
                                (Account(GITHUB, "h", "", "https://h"), Secret("t")),
                                (Account(GITHUB, "h", "l", "https://h"), Secret("a\nb"))):
            with self.assertRaises(CredentialError):
                store.save(account, secret)

    @unittest.skipUnless(os.name == "nt", "Диспетчер учётных данных есть только в Windows")
    def test_windows_credential_manager_roundtrip(self):
        from mkga.vcs.credentials import WindowsCredentialStore
        store = WindowsCredentialStore()
        host = f"mkga-test-{uuid.uuid4().hex[:8]}.invalid"
        account = Account(kind=GITHUB, host=host, login="tester", web_url=f"https://{host}")
        try:
            store.save(account, Secret(TOKEN))
            self.assertEqual(store.load(host)[1].token, TOKEN)
            self.assertIn(account, store.accounts())
        finally:
            store.delete(host, "tester")
        self.assertIsNone(store.load(host))
        self.assertEqual(target_name(host, "tester"), f"MKGA:vcs:{host}:tester")


class ApiCase(unittest.TestCase):
    def setUp(self):
        self.api = FakeApi()
        self.addCleanup(self.api.close)

    def auth_ok(self):
        for req in self.api.requests:
            if req.path.startswith("/api"):
                self.assertEqual(req.headers.get("Authorization"), f"Bearer {TOKEN}")
            self.assertNotIn(TOKEN, req.path + req.query)


class GitHubTests(ApiCase):
    def provider(self, token=TOKEN, client_id="Iv1.testclient"):
        return GitHubProvider(token, web_url=self.api.url, api_url=self.api.url + "/api", client_id=client_id)

    def test_device_login_waits_slows_down_and_gets_token(self):
        answers = iter([{"error": "authorization_pending"}, {"error": "slow_down"},
                        {"access_token": TOKEN, "token_type": "bearer"}])
        self.api.route("POST", "/login/device/code", lambda r: (200, {
            "device_code": "dev-123", "user_code": "ABCD-1234", "verification_uri": "https://github.com/login/device",
            "expires_in": 900, "interval": 5}))
        self.api.route("POST", "/login/oauth/access_token", lambda r: (200, next(answers)))
        p = self.provider(token=None)
        code = p.start_device_login()
        self.assertEqual((code.user_code, code.interval), ("ABCD-1234", 5))
        self.assertNotIn("dev-123", repr(code))
        slept = []
        secret = p.wait_device_login(code, sleep=slept.append)
        self.assertEqual(secret.token, TOKEN)
        self.assertAlmostEqual(sum(slept), 5 + 5 + 10, places=5)      # после slow_down интервал +5 секунд
        form = self.api.requests[1].form()
        self.assertEqual((form["client_id"], form["device_code"]), ("Iv1.testclient", "dev-123"))
        self.assertEqual(form["grant_type"], "urn:ietf:params:oauth:grant-type:device_code")
        self.assertIn("repo", self.api.requests[0].form()["scope"])

    def test_device_login_cancel_denied_and_expired(self):
        self.api.route("POST", "/login/device/code", lambda r: (200, {
            "device_code": "d", "user_code": "U", "verification_uri": "x", "expires_in": 900, "interval": 1}))
        p = self.provider(token=None)
        code = p.start_device_login()
        with self.assertRaises(remote.Cancelled):
            p.wait_device_login(code, cancel=lambda: True, sleep=lambda s: None)
        for error, word in (("access_denied", "отклонён"), ("expired_token", "истёк"), ("weird", "weird")):
            self.api.route("POST", "/login/oauth/access_token", lambda r, e=error: (200, {"error": e}))
            with self.subTest(error=error), self.assertRaises(RemoteError) as err:
                p.wait_device_login(code, sleep=lambda s: None)
            self.assertIn(word, str(err.exception))

    def test_without_client_id_only_token_login(self):
        p = GitHubProvider(None, web_url=self.api.url, api_url=self.api.url + "/api")
        self.assertFalse(p.device_flow_available)                       # remote_apps.json пока пуст
        with self.assertRaises(RemoteError):
            p.start_device_login()
        self.assertIn("/settings/tokens/new?scopes=repo", p.token_page_url())
        self.assertEqual(remote.client_id("github", {"schema": 1, "github": {"client_id": ""}}), "")

    def test_whoami_create_list_repos(self):
        self.api.route("GET", "/api/user", lambda r: (200, {"login": "ivan"}))
        created = {}

        def create(req):
            created.update(req.json())
            return 201, {"full_name": "ivan/moy-proekt", "clone_url": "https://github.com/ivan/moy-proekt.git",
                         "html_url": "https://github.com/ivan/moy-proekt", "private": True, "default_branch": "main"}

        self.api.route("POST", "/api/user/repos", create)
        self.api.route("GET", "/api/user/repos", lambda r: (200, [
            {"full_name": "ivan/a", "clone_url": "https://github.com/ivan/a.git", "html_url": "u", "private": False}]))
        p = self.provider()
        self.assertEqual(p.whoami(), "ivan")
        info = p.create_repo("Мой проект", private=True, description="детали")
        self.assertEqual(created, {"name": "moy-proekt", "private": True, "description": "детали", "auto_init": False})
        self.assertEqual(info.clone_url, "https://github.com/ivan/moy-proekt.git")
        self.assertEqual([(r.path, r.private) for r in p.list_repos()], [("ivan/a", False)])
        headers = {k.lower(): v for k, v in self.api.requests[0].headers.items()}
        self.assertEqual(headers.get("x-github-api-version"), "2022-11-28")
        self.auth_ok()

    def test_pull_requests_create_list_merge(self):
        pr = {"number": 7, "title": "Втулка 30", "head": {"ref": "dlina-30", "sha": "abc"}, "base": {"ref": "main"},
              "user": {"login": "ivan"}, "html_url": "https://github.com/ivan/p/pull/7", "draft": False}
        body = {}
        self.api.route("POST", "/api/repos/ivan/p/pulls", lambda r: (body.update(r.json()) or 201, pr))
        self.api.route("GET", "/api/repos/ivan/p/pulls", lambda r: (200, [pr]))
        self.api.route("GET", "/api/repos/ivan/p/commits/abc/check-runs", lambda r: (200, {
            "total_count": 2, "check_runs": [{"status": "completed", "conclusion": "success"},
                                             {"status": "in_progress", "conclusion": None}]}))
        self.api.route("PUT", "/api/repos/ivan/p/pulls/7/merge", lambda r: (200, {"merged": True, "sha": "m1"}))
        p = self.provider()
        made = p.create_pull_request("ivan/p", "dlina-30", "main", "  Втулка   30 ", "описание")
        self.assertEqual(body, {"title": "Втулка 30", "head": "dlina-30", "base": "main", "body": "описание"})
        self.assertEqual((made.number, made.web_url), (7, "https://github.com/ivan/p/pull/7"))
        listed = p.list_pull_requests("ivan/p")
        self.assertEqual([(x.number, x.source, x.target, x.author, x.checks) for x in listed],
                         [(7, "dlina-30", "main", "ivan", "pending")])
        self.assertEqual(p.merge_pull_request("ivan/p", 7), "m1")
        self.assertEqual(p.pulls_url("ivan/p"), f"{self.api.url}/ivan/p/pulls")
        with self.assertRaises(RemoteError):
            p.create_pull_request("ivan/p", "a", "main", "   ")
        self.auth_ok()

    def test_http_errors_are_russian_and_without_token(self):
        cases = [(401, {"message": "Bad credentials"}, {}, "токен неверный"),
                 (403, {"message": "Resource not accessible"}, {}, "права «repo»"),
                 (403, {"message": "API rate limit exceeded"}, {"X-RateLimit-Remaining": "0"}, "лимит"),
                 (404, {"message": "Not Found"}, {}, "не найдено"),
                 (422, {"message": "Repository creation failed.", "errors": [
                     {"message": "name already exists on this account"}]}, {}, "уже есть"),
                 (500, {"message": "boom"}, {}, "ошибкой 500")]
        p = self.provider()
        for status, data, headers, word in cases:
            self.api.route("GET", "/api/user", lambda r, s=status, d=data, h=headers: (s, d, h))
            self.api.route("POST", "/api/user/repos", lambda r, s=status, d=data, h=headers: (s, d, h))
            with self.subTest(status=status, word=word), self.assertRaises(RemoteError) as err:
                p.create_repo("x") if status == 422 else p.whoami()
            self.assertIn(word, str(err.exception))
            self.assertNotIn(TOKEN, str(err.exception))
            self.assertEqual(err.exception.status, status)

    def test_network_error(self):
        p = GitHubProvider(TOKEN, web_url="http://127.0.0.1:9", api_url="http://127.0.0.1:9/api")
        with self.assertRaises(RemoteError) as err:
            p.whoami()
        self.assertIn("Нет связи", str(err.exception))
        self.assertNotIn(TOKEN, str(err.exception))


class GitLabTests(ApiCase):
    def provider(self, token=TOKEN, client_id="gl-app-123456"):
        return GitLabProvider(self.api.url, token, client_id=client_id)

    def test_device_login_and_refresh(self):
        self.api.route("POST", "/oauth/authorize_device", lambda r: (200, {
            "device_code": "d", "user_code": "XYZ", "verification_uri": "https://gitlab.com/oauth/device",
            "verification_uri_complete": "https://gitlab.com/oauth/device?user_code=XYZ", "expires_in": 300,
            "interval": 1}))
        grants = []

        def token(req):
            form = req.form()
            grants.append(form["grant_type"])
            if form["grant_type"] == "refresh_token":
                return 200, {"access_token": "new-token", "refresh_token": "r2", "expires_in": 7200}
            return 200, {"access_token": TOKEN, "refresh_token": "r1", "expires_in": 7200}

        self.api.route("POST", "/oauth/token", token)
        p = self.provider(token=None)
        code = p.start_device_login()
        self.assertTrue(code.verification_uri_complete.endswith("XYZ"))
        secret = p.wait_device_login(code, sleep=lambda s: None)
        self.assertEqual((secret.token, secret.refresh_token), (TOKEN, "r1"))
        self.assertGreater(secret.expires_at, time.time() + 7000)
        self.assertIn("write_repository", self.api.requests[0].form()["scope"])
        # истёкший токен обновляется и сохраняется
        store = MemoryCredentialStore()
        account = Account(kind=GITLAB, host=p.host, login="ivan", web_url=p.web_url, method="device")
        old = Secret("old", refresh_token="r1", expires_at=time.time() - 10)
        fresh = remote.provider_for(account, old, store, client_id="gl-app-123456")
        self.assertEqual(fresh.token, "new-token")
        self.assertEqual(store.load(p.host)[1].refresh_token, "r2")
        self.assertEqual(grants, ["urn:ietf:params:oauth:grant-type:device_code", "refresh_token"])

    def test_projects_and_merge_requests(self):
        self.api.route("GET", "/api/v4/user", lambda r: (200, {"username": "ivan"}))
        sent = {}
        self.api.route("POST", "/api/v4/projects", lambda r: (sent.update(r.json()) or 201, {
            "path_with_namespace": "ivan/moy-proekt", "http_url_to_repo": "https://gitlab.com/ivan/moy-proekt.git",
            "web_url": "https://gitlab.com/ivan/moy-proekt", "visibility": "private"}))
        self.api.route("GET", "/api/v4/projects", lambda r: (200, []))
        mr = {"iid": 3, "title": "Ось", "source_branch": "os", "target_branch": "main", "author": {"username": "ivan"},
              "web_url": "https://gitlab.com/ivan/p/-/merge_requests/3"}
        self.api.route("POST", "/api/v4/projects/ivan%2Fp/merge_requests", lambda r: (201, mr))
        self.api.route("GET", "/api/v4/projects/ivan%2Fp/merge_requests", lambda r: (200, [mr]))
        self.api.route("GET", "/api/v4/projects/ivan%2Fp/merge_requests/3",
                       lambda r: (200, {**mr, "head_pipeline": {"status": "failed"}}))
        self.api.route("PUT", "/api/v4/projects/ivan%2Fp/merge_requests/3/merge",
                       lambda r: (200, {"state": "merged", "merge_commit_sha": "m3"}))
        p = self.provider()
        self.assertEqual(p.whoami(), "ivan")
        info = p.create_repo("Мой проект", private=True)
        self.assertEqual(sent, {"name": "Мой проект", "path": "moy-proekt", "visibility": "private",
                                "description": "", "initialize_with_readme": False})
        self.assertEqual(info.clone_url, "https://gitlab.com/ivan/moy-proekt.git")
        self.assertEqual(p.list_repos(), [])
        self.assertEqual(p.create_pull_request("ivan/p", "os", "main", "Ось").number, 3)
        self.assertEqual([(m.number, m.checks) for m in p.list_pull_requests("ivan/p")], [(3, "failure")])
        self.assertEqual(p.merge_pull_request("ivan/p", 3), "m3")
        self.assertIn("/-/user_settings/personal_access_tokens", p.token_page_url())
        self.assertEqual(p.pulls_url("ivan/p"), f"{self.api.url}/ivan/p/-/merge_requests")
        self.auth_ok()

    def test_own_server_has_no_device_flow(self):
        p = GitLabProvider("https://git.example.ru")
        self.assertFalse(p.device_flow_available)
        self.assertEqual(p.api_url, "https://git.example.ru/api/v4")

    def test_provider_for_remote_uses_saved_account(self):
        store = MemoryCredentialStore()
        host = self.api.url.split("://")[1]
        store.save(Account(kind=GITLAB, host=host, login="ivan", web_url=self.api.url), Secret(TOKEN))
        provider, ref, account = remote.provider_for_remote(f"{self.api.url}/ivan/p.git", store)
        self.assertIsInstance(provider, GitLabProvider)
        self.assertEqual((ref.path, account.login, provider.token), ("ivan/p", "ivan", TOKEN))
        gh, _ref, acc = remote.provider_for_remote("https://github.com/a/b", store)
        self.assertIsInstance(gh, GitHubProvider)
        self.assertIsNone(acc)


class AppsFileTests(unittest.TestCase):
    def test_apps_file_is_valid_and_github_app_registered(self):
        data = json.loads(remote.APPS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], 1)
        for service in ("github", "gitlab.com"):
            self.assertIn("client_id", data[service])
        self.assertTrue(remote.client_id("github").startswith("Ov23"))       # приложение MKGA, 03.12.2026
        self.assertTrue(GitHubProvider().device_flow_available)
        self.assertEqual(remote.client_id("github", {"schema": 1, "github": {"client_id": "Ov23liABCDEF12"}}),
                         "Ov23liABCDEF12")
        self.assertEqual(remote.client_id("github", {"schema": 1, "github": {"client_id": "bad id!"}}), "")


if __name__ == "__main__":
    unittest.main()
