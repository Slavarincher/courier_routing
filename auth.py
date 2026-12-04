from __future__ import annotations

import json
import re
import secrets
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from werkzeug.security import check_password_hash, generate_password_hash

ROLES = {"dispatcher": "Диспетчер", "courier": "Курьер"}
LOGIN_RE = re.compile(r"^[A-Za-z0-9_.]{3,32}$")


@dataclass
class User:
    login: str
    full_name: str
    role: str
    password_hash: str
    courier_id: Optional[str] = None

    @property
    def role_label(self) -> str:
        return ROLES.get(self.role, self.role)

    @property
    def initials(self) -> str:
        parts = self.full_name.split()
        return "".join(p[0] for p in parts[:2]).upper() or self.login[:2].upper()

    @property
    def short_name(self) -> str:
        parts = self.full_name.split()
        if len(parts) >= 3:
            return "{} {}. {}.".format(parts[0], parts[1][0], parts[2][0])
        if len(parts) == 2:
            return "{} {}.".format(parts[0], parts[1][0])
        return self.full_name


class UserStore:
    def __init__(self, path: Path, demo: List[dict]):
        self.path = path
        self.lock = threading.Lock()
        self.users: Dict[str, User] = {}
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            for u in data.get("users", []):
                self.users[u["login"].lower()] = User(**u)
        else:
            for d in demo:
                self.users[d["login"].lower()] = User(login=d["login"], full_name=d["full_name"], role=d["role"],
                                                      password_hash=generate_password_hash(d["password"], method="pbkdf2:sha256"),
                                                      courier_id=d.get("courier_id"))
            self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"users": [asdict(u) for u in self.users.values()]}
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def get(self, login: Optional[str]) -> Optional[User]:
        if not login:
            return None
        return self.users.get(login.lower())

    def authenticate(self, login: str, password: str) -> Optional[User]:
        u = self.get((login or "").strip())
        if u and check_password_hash(u.password_hash, password or ""):
            return u
        return None

    def taken_couriers(self) -> Dict[str, str]:
        return {u.courier_id: u.login for u in self.users.values() if u.courier_id}

    def register(self, form: dict, courier_ids: Dict[str, str]) -> Tuple[Optional[User], Dict[str, str]]:
        errors: Dict[str, str] = {}
        full_name = " ".join((form.get("full_name") or "").split())
        login = (form.get("login") or "").strip()
        password = form.get("password") or ""
        password2 = form.get("password2") or ""
        role = form.get("role") or ""
        courier_id = form.get("courier_id") or None

        if len(full_name.split()) < 2:
            errors["full_name"] = "Укажите фамилию и имя"
        if not LOGIN_RE.match(login):
            errors["login"] = "От 3 до 32 символов: латинские буквы, цифры, точка, подчеркивание"
        elif self.get(login):
            errors["login"] = "Пользователь с таким логином уже существует"
        if len(password) < 6:
            errors["password"] = "Пароль должен содержать не менее 6 символов"
        elif not (re.search(r"[A-Za-zА-Яа-я]", password) and re.search(r"\d", password)):
            errors["password"] = "Пароль должен содержать буквы и цифры"
        if password != password2:
            errors["password2"] = "Пароли не совпадают"
        if role not in ROLES:
            errors["role"] = "Выберите роль"
        if role == "courier":
            if courier_id not in courier_ids:
                errors["courier_id"] = "Выберите курьера из Базы Знаний"
            elif courier_id in self.taken_couriers():
                errors["courier_id"] = "Этот курьер уже привязан к другой учетной записи"
        else:
            courier_id = None
        if errors:
            return None, errors
        with self.lock:
            user = User(login=login, full_name=full_name, role=role,
                        password_hash=generate_password_hash(password, method="pbkdf2:sha256"), courier_id=courier_id)
            self.users[login.lower()] = user
            self.save()
        return user, {}


def secret_key(path: Path) -> str:
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    key = secrets.token_hex(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(key, encoding="utf-8")
    return key
