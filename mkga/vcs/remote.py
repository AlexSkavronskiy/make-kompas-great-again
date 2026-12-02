"""GitHub и GitLab для мода «Версии проекта» (задача A11): вход, репозитории на сайте, запросы на слияние.

Нормативно: `docs/tasks/A11-remote-repositories.md`, `docs/AI_AND_VERSIONS.md` (раздел 2, решение 5). Без новых
зависимостей: `urllib`, `json`. **Сеть только по явному нажатию человека**: эти функции вызывает окно мода по кнопке
(«Войти», «Создать репозиторий», «Запросы на слияние»…), фоновых запросов нет.

    provider = provider_for(account, secret)          # GitHubProvider или GitLabProvider(base_url)
    provider.whoami()                                 # логин по токену
    provider.create_repo("Мой проект", private=True)  # RepoInfo(clone_url=..., web_url=...)
    provider.list_pull_requests("owner/repo")

Вход (`device_login`): OAuth Device Flow. Сервис выдаёт короткий код, человек открывает страницу сайта, вводит код
и подтверждает; мод опрашивает сервис с выданным интервалом, пока не получит токен (или отмены, или конца срока).
Для этого у MKGA должно быть зарегистрировано приложение (Client ID в `remote_apps.json`); пока Client ID нет,
работает только вход токеном. Своему GitLab-серверу приложения MKGA нет: только токен.

Токен передаётся только в заголовке `Authorization` запросов к API и никогда не печатается: `RemoteError` содержит
код и текст ответа сервера, но не заголовки и не адреса с токеном.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .credentials import GITHUB, GITLAB, Account, CredentialStore, Secret

APPS_FILE = Path(__file__).with_name("remote_apps.json")
USER_AGENT = "MKGA-versions"          # общее имя программы: ни имени пользователя, ни пути
TIMEOUT = 30
GITHUB_HOST = "github.com"
GITLAB_HOST = "gitlab.com"

#: Права токена (GitHub classic: repo; GitLab: api и write_repository).
GITHUB_SCOPES = "repo read:user"
GITLAB_SCOPES = "api read_user write_repository"


class RemoteError(RuntimeError):
    """Сайт не выполнил запрос (текст понятен пользователю; токена в тексте нет)."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


# --- адреса ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class RemoteRef:
    """Разобранный адрес репозитория на сайте: `https://<хост>/<путь>.git`."""
    scheme: str
    host: str          # с портом, если он задан
    path: str          # owner/repo или group/sub/project (без .git)

    @property
    def web_url(self) -> str:
        return f"{self.scheme}://{self.host}/{self.path}"

    @property
    def clone_url(self) -> str:
        return f"{self.web_url}.git"


def _local_host(host: str) -> bool:
    name = host.rsplit(":", 1)[0] if not host.startswith("[") else host
    return name in ("127.0.0.1", "localhost", "[::1]")


def parse_remote_url(url: str) -> RemoteRef:
    """Разобрать https-адрес репозитория. Логин и пароль в адресе запрещены (токен туда не вписывается)."""
    text = str(url).strip()
    parts = urllib.parse.urlsplit(text)
    if parts.scheme not in ("https", "http"):
        raise RemoteError("Нужен адрес вида https://github.com/<владелец>/<проект>.git (адреса ssh и git@ MKGA не "
                          "поддерживает: вход идёт по токену)")
    if parts.scheme == "http" and not _local_host(parts.netloc):
        raise RemoteError("Адрес должен начинаться с https:// (обычный http передал бы токен открыто)")
    if "@" in parts.netloc:
        raise RemoteError("В адресе не должно быть логина и пароля (часть до «@»): MKGA передаёт токен git-у сам, "
                          "а в адресе он сохранился бы в .git/config открытым текстом")
    if parts.query or parts.fragment:
        raise RemoteError("В адресе репозитория не должно быть «?» и «#»")
    path = parts.path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    segments = [s for s in path.split("/") if s]
    if len(segments) < 2 or any(s in (".", "..") for s in segments):
        raise RemoteError("В адресе нужны владелец и имя проекта: https://<сайт>/<владелец>/<проект>")
    if not parts.netloc:
        raise RemoteError("В адресе нет сайта")
    return RemoteRef(scheme=parts.scheme, host=parts.netloc.lower(), path="/".join(segments))


def host_of(web_url: str) -> str:
    parts = urllib.parse.urlsplit(web_url.strip())
    if parts.scheme not in ("https", "http") or not parts.netloc or "@" in parts.netloc:
        raise RemoteError("Адрес сервера должен быть вида https://gitlab.example.ru")
    if parts.scheme == "http" and not _local_host(parts.netloc):
        raise RemoteError("Адрес сервера должен начинаться с https://")
    return parts.netloc.lower()


def normalize_web_url(web_url: str) -> str:
    """`gitlab.example.ru/` -> `https://gitlab.example.ru` (без пути и косой черты в конце)."""
    text = web_url.strip()
    if "://" not in text:
        text = "https://" + text
    parts = urllib.parse.urlsplit(text)
    host_of(text)
    base = f"{parts.scheme}://{parts.netloc.lower()}{parts.path.rstrip('/')}"
    return base


# --- приложения MKGA (Client ID для входа через браузер) ----------------------------------------------------
def load_apps(path: str | Path | None = None) -> dict:
    """`remote_apps.json`: Client ID приложений MKGA на GitHub и GitLab.com (публичные, секрета нет)."""
    file = Path(path) if path is not None else APPS_FILE
    try:
        data = json.loads(file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("schema") != 1:
        return {}
    return data


def client_id(service: str, apps: dict | None = None) -> str:
    """Client ID для `github` или `gitlab.com` ("" если приложение ещё не зарегистрировано)."""
    data = load_apps() if apps is None else apps
    entry = data.get(service) or {}
    value = str(entry.get("client_id") or "").strip()
    return value if re.fullmatch(r"[A-Za-z0-9._-]{8,128}", value) else ""


# --- HTTP ---------------------------------------------------------------------------------------------------
def _message_of(body: bytes) -> str:
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return body.decode("utf-8", "replace").strip()[:200]
    if isinstance(data, dict):
        parts = []
        for key in ("message", "error_description", "error"):
            value = data.get(key)
            if isinstance(value, str) and value:
                parts.append(value)
                break
            if isinstance(value, (list, dict)) and value:
                parts.append(json.dumps(value, ensure_ascii=False)[:200])
                break
        errors = data.get("errors")
        if isinstance(errors, list):
            for e in errors[:3]:
                if isinstance(e, dict) and e.get("message"):
                    parts.append(str(e["message"]))
                elif isinstance(e, str):
                    parts.append(e)
        return "; ".join(parts)[:300]
    return str(data)[:200]


def _http_error(status: int, body: bytes, headers, service: str) -> RemoteError:
    text = _message_of(body)
    detail = f" Ответ сервера: {text}" if text else ""
    remaining = headers.get("X-RateLimit-Remaining") if headers is not None else None
    if status == 401:
        return RemoteError(f"{service} не принял вход (401): токен неверный, истёк или отозван. Войдите заново "
                           f"(«Сервер…» → «Учётные записи»).{detail}", status)
    if status == 429 or (status == 403 and remaining == "0"):
        return RemoteError(f"{service}: превышен лимит запросов, повторите через несколько минут.{detail}", status)
    if status == 403:
        need = "repo" if service == "GitHub" else "api"
        return RemoteError(f"{service}: недостаточно прав (403). У токена должны быть права «{need}».{detail}", status)
    if status == 404:
        return RemoteError(f"{service}: не найдено (404). Проверьте адрес и что у вашей учётной записи есть доступ."
                           f"{detail}", status)
    if status in (409, 422):
        if "already exists" in text or "has already been taken" in text:
            return RemoteError(f"{service}: репозиторий с таким именем уже есть. Выберите другое имя или «Выбрать "
                               f"существующий».{detail}", status)
        return RemoteError(f"{service} отклонил запрос ({status}).{detail}", status)
    return RemoteError(f"{service} ответил ошибкой {status}.{detail}", status)


class Http:
    """Запросы JSON к одному сайту. `opener` подменяется в тестах."""

    def __init__(self, service: str, opener: Callable = urllib.request.urlopen, timeout: float = TIMEOUT):
        self.service = service
        self.opener = opener
        self.timeout = timeout

    def request(self, method: str, url: str, *, token: str | None = None, json_body=None, form: dict | None = None,
                headers: dict | None = None, allow: tuple[int, ...] = ()) -> tuple[int, object, dict]:
        """(код, JSON-ответ или None, заголовки). Ошибка HTTP: `RemoteError`, кроме кодов из `allow`."""
        hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        hdrs.update(headers or {})
        data = None
        if json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        elif form is not None:
            data = urllib.parse.urlencode(form).encode("ascii")
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with self.opener(req, timeout=self.timeout) as resp:      # noqa: S310 (адрес проверен: https)
                status = resp.status
                body = resp.read()
                resp_headers = dict(resp.headers.items())
        except urllib.error.HTTPError as e:
            body = e.read() if hasattr(e, "read") else b""
            if e.code in allow:
                return e.code, _json(body), dict(e.headers.items()) if e.headers else {}
            raise _http_error(e.code, body, e.headers, self.service) from None
        except urllib.error.URLError as e:
            host = urllib.parse.urlsplit(url).netloc
            raise RemoteError(f"Нет связи с {host}: {e.reason}. Проверьте интернет и адрес сервера.") from None
        except (TimeoutError, OSError) as e:
            host = urllib.parse.urlsplit(url).netloc
            raise RemoteError(f"Нет связи с {host}: {e}. Проверьте интернет и адрес сервера.") from None
        return status, _json(body), resp_headers


def _json(body: bytes):
    if not body:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


# --- общий контракт ---------------------------------------------------------------------------------------
@dataclass
class DeviceCode:
    """Код для входа через браузер: человек открывает `verification_uri` и вводит `user_code`."""
    device_code: str
    user_code: str
    verification_uri: str
    expires_in: int
    interval: int
    verification_uri_complete: str = ""

    def __repr__(self) -> str:                   # device_code тоже секрет на время входа
        return f"DeviceCode(user_code={self.user_code!r}, uri={self.verification_uri!r})"


@dataclass
class RepoInfo:
    """Репозиторий на сайте."""
    path: str                 # owner/repo или group/project
    clone_url: str
    web_url: str
    private: bool = True
    default_branch: str = "main"
    description: str = ""


@dataclass
class PullRequest:
    """Запрос на слияние (Pull Request на GitHub, Merge Request на GitLab)."""
    number: int
    title: str
    source: str
    target: str
    author: str
    web_url: str
    checks: str = ""          # success | failure | pending | "" (проверок нет)
    draft: bool = False
    extra: dict = field(default_factory=dict)


CHECK_WORDS = {"success": "пройдены", "failure": "не пройдены", "pending": "идут", "": "нет"}


class Cancelled(RemoteError):
    """Вход отменён человеком."""


class Provider:
    """Общий контракт GitHub и GitLab."""
    kind = ""
    name = ""

    def __init__(self, web_url: str, token: str | None = None, *, api_url: str | None = None,
                 opener: Callable = urllib.request.urlopen, client_id: str | None = None):
        self.web_url = normalize_web_url(web_url)
        self.host = host_of(self.web_url)
        self.api_url = (api_url or self._default_api()).rstrip("/")
        self.token = token
        self.http = Http(self.name, opener)
        self._client_id = client_id

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.web_url!r})"

    def _default_api(self) -> str:
        raise NotImplementedError

    def _need_token(self) -> str:
        if not self.token:
            raise RemoteError(f"Сначала войдите в {self.name}")
        return self.token

    def _api(self, method: str, path: str, **kw):
        status, data, headers = self.http.request(method, self.api_url + path, token=self._need_token(),
                                                  headers=self._headers(), **kw)
        return data

    def _headers(self) -> dict:
        return {}

    # --- вход ------------------------------------------------------------------------
    @property
    def client_id(self) -> str:
        return self._client_id if self._client_id is not None else ""

    @property
    def device_flow_available(self) -> bool:
        return bool(self.client_id)

    def token_page_url(self) -> str:
        """Страница сайта, где человек создаёт токен с нужными правами."""
        raise NotImplementedError

    def _device_start(self) -> tuple[str, dict]:
        raise NotImplementedError

    def _device_poll(self) -> tuple[str, dict]:
        raise NotImplementedError

    def start_device_login(self) -> DeviceCode:
        """Шаг 1 входа через браузер: получить код для человека."""
        if not self.client_id:
            raise RemoteError(f"Вход через браузер в {self.name} пока недоступен (приложение MKGA не "
                              "зарегистрировано): войдите токеном")
        url, form = self._device_start()
        _status, data, _h = self.http.request("POST", url, form=form)
        if not isinstance(data, dict) or not data.get("device_code") or not data.get("user_code"):
            raise RemoteError(f"{self.name} не выдал код входа: {_message_of(json.dumps(data or {}).encode())}")
        return DeviceCode(device_code=str(data["device_code"]), user_code=str(data["user_code"]),
                          verification_uri=str(data.get("verification_uri") or data.get("verification_url") or ""),
                          verification_uri_complete=str(data.get("verification_uri_complete") or ""),
                          expires_in=int(data.get("expires_in") or 900), interval=max(1, int(data.get("interval") or 5)))

    def wait_device_login(self, code: DeviceCode, cancel: Callable[[], bool] = lambda: False,
                          sleep: Callable[[float], None] = time.sleep) -> Secret:
        """Шаг 2: опрашивать сервис с интервалом, пока человек не подтвердит код (или отмена, или срок)."""
        url, form = self._device_poll()
        form = {**form, "device_code": code.device_code,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}
        interval = code.interval
        deadline = time.monotonic() + code.expires_in
        while True:
            waited = 0.0
            while waited < interval:                   # отмена проверяется часто, а запрос раз в интервал
                if cancel():
                    raise Cancelled("Вход отменён")
                step = min(0.2, interval - waited)
                sleep(step)
                waited += step
            if time.monotonic() > deadline:
                raise RemoteError("Срок кода входа истёк: начните вход заново")
            _status, data, _h = self.http.request("POST", url, form=form, allow=(400, 401, 403))
            data = data if isinstance(data, dict) else {}
            if data.get("access_token"):
                expires = data.get("expires_in")
                return Secret(token=str(data["access_token"]), refresh_token=data.get("refresh_token") or None,
                              expires_at=time.time() + float(expires) if expires else None)
            error = data.get("error") or ""
            if error == "authorization_pending":
                continue
            if error == "slow_down":
                interval += 5
                continue
            if error in ("expired_token", "token_expired"):
                raise RemoteError("Срок кода входа истёк: начните вход заново")
            if error == "access_denied":
                raise RemoteError("Вход отклонён на сайте")
            raise RemoteError(f"{self.name}: вход не удался ({error or 'неизвестный ответ'})")

    def refresh(self, secret: Secret) -> Secret:
        """Обновить истёкший токен входа через браузер (GitLab); у GitHub токены не истекают."""
        return secret

    # --- API -------------------------------------------------------------------------
    def whoami(self) -> str:
        raise NotImplementedError

    def create_repo(self, name: str, private: bool = True, description: str = "") -> RepoInfo:
        raise NotImplementedError

    def list_repos(self) -> list[RepoInfo]:
        raise NotImplementedError

    def create_pull_request(self, repo_path: str, source: str, target: str, title: str,
                            body: str = "") -> PullRequest:
        raise NotImplementedError

    def list_pull_requests(self, repo_path: str) -> list[PullRequest]:
        raise NotImplementedError

    def merge_pull_request(self, repo_path: str, number: int) -> str:
        raise NotImplementedError

    def pulls_url(self, repo_path: str) -> str:
        raise NotImplementedError

    def account(self, login: str, method: str) -> Account:
        return Account(kind=self.kind, host=self.host, login=login, web_url=self.web_url, method=method)


def _check_name(name: str) -> str:
    text = str(name).strip()
    if not text:
        raise RemoteError("Имя репозитория не может быть пустым")
    if len(text) > 100:
        raise RemoteError("Имя репозитория слишком длинное (больше 100 знаков)")
    return text


def repo_slug(name: str) -> str:
    """Имя репозитория, которое примут оба сайта: латиница, цифры, «-», «_», «.» (кириллица транслитерируется)."""
    table = str.maketrans({"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z",
                           "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
                           "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh",
                           "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya"})
    text = str(name).strip().lower().translate(table)
    text = re.sub(r"[^a-z0-9._-]+", "-", text).strip("-.")
    return text[:100] or "project"


class GitHubProvider(Provider):
    kind, name = GITHUB, "GitHub"

    def __init__(self, token: str | None = None, *, web_url: str = "https://github.com", api_url: str | None = None,
                 opener: Callable = urllib.request.urlopen, client_id: str | None = None):
        super().__init__(web_url, token, api_url=api_url, opener=opener, client_id=client_id)

    def _default_api(self) -> str:
        return "https://api.github.com" if self.host == GITHUB_HOST else f"{self.web_url}/api/v3"

    def _headers(self) -> dict:
        return {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}

    @property
    def client_id(self) -> str:
        if self._client_id is not None:
            return self._client_id
        return client_id(GITHUB) if self.host == GITHUB_HOST else ""

    def token_page_url(self) -> str:
        return f"{self.web_url}/settings/tokens/new?scopes=repo,read:user&description=MKGA"

    def _device_start(self):
        return f"{self.web_url}/login/device/code", {"client_id": self.client_id, "scope": GITHUB_SCOPES}

    def _device_poll(self):
        return f"{self.web_url}/login/oauth/access_token", {"client_id": self.client_id}

    def whoami(self) -> str:
        data = self._api("GET", "/user")
        if not isinstance(data, dict) or not data.get("login"):
            raise RemoteError("GitHub не вернул имя учётной записи")
        return str(data["login"])

    @staticmethod
    def _repo(data: dict) -> RepoInfo:
        return RepoInfo(path=str(data.get("full_name") or ""), clone_url=str(data.get("clone_url") or ""),
                        web_url=str(data.get("html_url") or ""), private=bool(data.get("private")),
                        default_branch=str(data.get("default_branch") or "main"),
                        description=str(data.get("description") or ""))

    def create_repo(self, name: str, private: bool = True, description: str = "") -> RepoInfo:
        data = self._api("POST", "/user/repos", json_body={"name": repo_slug(_check_name(name)), "private": private,
                                                           "description": description, "auto_init": False})
        return self._repo(data or {})

    def list_repos(self) -> list[RepoInfo]:
        data = self._api("GET", "/user/repos?per_page=100&sort=updated&affiliation=owner,collaborator,"
                                "organization_member")
        return [self._repo(d) for d in data or [] if isinstance(d, dict)]

    def _checks(self, repo_path: str, sha: str) -> str:
        try:
            data = self._api("GET", f"/repos/{repo_path}/commits/{sha}/check-runs?per_page=100")
        except RemoteError:
            return ""
        runs = (data or {}).get("check_runs") or []
        if not runs:
            return ""
        if any(r.get("status") != "completed" for r in runs):
            return "pending"
        ok = ("success", "neutral", "skipped")
        return "success" if all(r.get("conclusion") in ok for r in runs) else "failure"

    def _pr(self, repo_path: str, d: dict, checks: bool) -> PullRequest:
        head = d.get("head") or {}
        return PullRequest(number=int(d.get("number") or 0), title=str(d.get("title") or ""),
                           source=str(head.get("ref") or ""), target=str((d.get("base") or {}).get("ref") or ""),
                           author=str((d.get("user") or {}).get("login") or ""), web_url=str(d.get("html_url") or ""),
                           draft=bool(d.get("draft")),
                           checks=self._checks(repo_path, str(head.get("sha"))) if checks and head.get("sha") else "")

    def create_pull_request(self, repo_path, source, target, title, body=""):
        data = self._api("POST", f"/repos/{repo_path}/pulls",
                         json_body={"title": _title(title), "head": source, "base": target, "body": body})
        return self._pr(repo_path, data or {}, checks=False)

    def list_pull_requests(self, repo_path):
        data = self._api("GET", f"/repos/{repo_path}/pulls?state=open&per_page=50")
        return [self._pr(repo_path, d, checks=True) for d in data or [] if isinstance(d, dict)]

    def merge_pull_request(self, repo_path, number):
        data = self._api("PUT", f"/repos/{repo_path}/pulls/{int(number)}/merge", json_body={"merge_method": "merge"})
        if not isinstance(data, dict) or not data.get("merged"):
            raise RemoteError(f"GitHub не слил запрос: {(data or {}).get('message') or 'неизвестная причина'}")
        return str(data.get("sha") or "")

    def pulls_url(self, repo_path):
        return f"{self.web_url}/{repo_path}/pulls"


class GitLabProvider(Provider):
    kind, name = GITLAB, "GitLab"

    def __init__(self, web_url: str = "https://gitlab.com", token: str | None = None, *, api_url: str | None = None,
                 opener: Callable = urllib.request.urlopen, client_id: str | None = None):
        super().__init__(web_url, token, api_url=api_url, opener=opener, client_id=client_id)

    def _default_api(self) -> str:
        return f"{self.web_url}/api/v4"

    @property
    def client_id(self) -> str:
        if self._client_id is not None:
            return self._client_id
        return client_id(GITLAB_HOST) if self.host == GITLAB_HOST else ""

    def token_page_url(self) -> str:
        return (f"{self.web_url}/-/user_settings/personal_access_tokens?name=MKGA"
                f"&scopes=api,read_user,write_repository")

    def _device_start(self):
        return f"{self.web_url}/oauth/authorize_device", {"client_id": self.client_id, "scope": GITLAB_SCOPES}

    def _device_poll(self):
        return f"{self.web_url}/oauth/token", {"client_id": self.client_id}

    def refresh(self, secret: Secret) -> Secret:
        if not secret.refresh_token or not self.client_id:
            return secret
        _status, data, _h = self.http.request("POST", f"{self.web_url}/oauth/token", form={
            "client_id": self.client_id, "refresh_token": secret.refresh_token, "grant_type": "refresh_token"})
        if not isinstance(data, dict) or not data.get("access_token"):
            raise RemoteError("GitLab не обновил вход: войдите заново")
        expires = data.get("expires_in")
        return Secret(token=str(data["access_token"]), refresh_token=data.get("refresh_token") or secret.refresh_token,
                      expires_at=time.time() + float(expires) if expires else None)

    @staticmethod
    def _pid(repo_path: str) -> str:
        return urllib.parse.quote(repo_path, safe="")

    def whoami(self) -> str:
        data = self._api("GET", "/user")
        if not isinstance(data, dict) or not data.get("username"):
            raise RemoteError("GitLab не вернул имя учётной записи")
        return str(data["username"])

    @staticmethod
    def _repo(data: dict) -> RepoInfo:
        return RepoInfo(path=str(data.get("path_with_namespace") or ""),
                        clone_url=str(data.get("http_url_to_repo") or ""), web_url=str(data.get("web_url") or ""),
                        private=data.get("visibility", "private") != "public",
                        default_branch=str(data.get("default_branch") or "main"),
                        description=str(data.get("description") or ""))

    def create_repo(self, name: str, private: bool = True, description: str = "") -> RepoInfo:
        title = _check_name(name)
        data = self._api("POST", "/projects", json_body={
            "name": title, "path": repo_slug(title), "visibility": "private" if private else "public",
            "description": description, "initialize_with_readme": False})
        return self._repo(data or {})

    def list_repos(self) -> list[RepoInfo]:
        data = self._api("GET", "/projects?membership=true&order_by=last_activity_at&per_page=100&simple=true")
        return [self._repo(d) for d in data or [] if isinstance(d, dict)]

    def _mr(self, d: dict, checks: str = "") -> PullRequest:
        return PullRequest(number=int(d.get("iid") or 0), title=str(d.get("title") or ""),
                           source=str(d.get("source_branch") or ""), target=str(d.get("target_branch") or ""),
                           author=str((d.get("author") or {}).get("username") or ""), web_url=str(d.get("web_url") or ""),
                           draft=bool(d.get("draft") or d.get("work_in_progress")), checks=checks)

    @staticmethod
    def _pipeline_state(status: str | None) -> str:
        if not status:
            return ""
        if status == "success":
            return "success"
        if status in ("failed", "canceled"):
            return "failure"
        return "pending"

    def create_pull_request(self, repo_path, source, target, title, body=""):
        data = self._api("POST", f"/projects/{self._pid(repo_path)}/merge_requests", json_body={
            "source_branch": source, "target_branch": target, "title": _title(title), "description": body})
        return self._mr(data or {})

    def list_pull_requests(self, repo_path):
        pid = self._pid(repo_path)
        data = self._api("GET", f"/projects/{pid}/merge_requests?state=opened&per_page=50")
        out = []
        for d in data or []:
            if not isinstance(d, dict):
                continue
            checks = ""
            try:
                one = self._api("GET", f"/projects/{pid}/merge_requests/{int(d.get('iid') or 0)}")
                checks = self._pipeline_state(((one or {}).get("head_pipeline") or {}).get("status"))
            except RemoteError:
                pass
            out.append(self._mr(d, checks))
        return out

    def merge_pull_request(self, repo_path, number):
        data = self._api("PUT", f"/projects/{self._pid(repo_path)}/merge_requests/{int(number)}/merge")
        if not isinstance(data, dict) or data.get("state") != "merged":
            raise RemoteError("GitLab не слил запрос: проверьте его состояние на сайте")
        return str(data.get("merge_commit_sha") or "")

    def pulls_url(self, repo_path):
        return f"{self.web_url}/{repo_path}/-/merge_requests"


def _title(title: str) -> str:
    text = " ".join(str(title).split())
    if not text:
        raise RemoteError("Название запроса на слияние не может быть пустым")
    return text[:250]


def make_provider(kind: str, web_url: str, token: str | None = None, **kw) -> Provider:
    """Провайдер по виду сервиса и адресу сайта."""
    if kind == GITHUB:
        return GitHubProvider(token, web_url=web_url, **kw)
    if kind == GITLAB:
        return GitLabProvider(web_url, token, **kw)
    raise RemoteError(f"неизвестный сервис: {kind!r}")


def provider_for(account: Account, secret: Secret | None = None, store: CredentialStore | None = None,
                 **kw) -> Provider:
    """Провайдер для учётной записи; истёкший токен GitLab обновляется и сохраняется в хранилище."""
    provider = make_provider(account.kind, account.web_url, secret.token if secret else None, **kw)
    if secret is not None and secret.expired() and secret.refresh_token:
        fresh = provider.refresh(secret)
        provider.token = fresh.token
        if store is not None and fresh is not secret:
            store.save(account, fresh)
    return provider


def guess_kind(host: str, store: CredentialStore | None = None) -> str:
    """Вид сервиса по хосту: github.com это GitHub; известная учётная запись решает; остальное считаем GitLab."""
    host = host.lower()
    if host == GITHUB_HOST:
        return GITHUB
    if store is not None:
        for account in store.accounts():
            if account.host == host:
                return account.kind
    return GITLAB


def provider_for_remote(url: str, store: CredentialStore, **kw) -> tuple[Provider, RemoteRef, Account | None]:
    """Провайдер для адреса remote: с токеном, если человек вошёл в этот сайт; иначе без токена."""
    ref = parse_remote_url(url)
    found = store.load(ref.host)
    if found is not None:
        account, secret = found
        return provider_for(account, secret, store, **kw), ref, account
    kind = guess_kind(ref.host, store)
    return make_provider(kind, f"{ref.scheme}://{ref.host}", None, **kw), ref, None
