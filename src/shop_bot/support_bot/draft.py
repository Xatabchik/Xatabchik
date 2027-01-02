"""Переходы черновика. Идентификаторы из БД не попадают в callback_data."""
from dataclasses import dataclass, field
from secrets import token_hex
from time import time

from shop_bot import smart_support


FIELDS = {"region": "Регион", "operator": "Оператор", "program": "Программа"}
FILES = {"ping": "Скриншот пинга", "settings": "Настройки программы", "receipt": "Подтверждение оплаты"}
PAYMENT_CATEGORIES = {"missing", "renewal", "balance"}
TTL = 60 * 60
PAGE = 8


@dataclass
class Draft:
    user_id: int
    existing_ticket_id: int | None = None
    existing_payment_id: str | None = None
    receipt_on_file: bool = False
    payments_only: bool = False
    step: str = "category"
    offset: int = 0
    search: str = ""
    data: dict = field(default_factory=dict)
    payment: dict = field(default_factory=dict)
    key_label: str = ""
    files: dict = field(default_factory=dict)
    history: list = field(default_factory=list)
    buttons: dict = field(default_factory=dict)
    expires: float = 0

    @property
    def category(self):
        return self.data.get("category")

    @property
    def image_only(self):
        return bool(self.data.get("internal") or self.payment.get("internal"))

    @property
    def reuse_receipt(self):
        return self.receipt_on_file and self.existing_payment_id == self.data.get("payment_id")

    @property
    def next_field(self):
        return next((name for name in FIELDS if not self.data.get(name)), None)

    def refresh(self):
        self.buttons.clear()
        self.expires = time() + TTL

    def button(self, action, value=None):
        token = f"draft:{token_hex(8)}"
        self.buttons[token] = (action, value)
        return token

    def go(self, step):
        self.search = ""
        # Повторные правки профиля не раздувают историю переходов.
        if step == "profile":
            for i, (name, _) in enumerate(self.history):
                if name == step:
                    self.history = self.history[:i]
                    self.step, self.offset = step, 0
                    return
        self.history.append((self.step, self.offset))
        self.step, self.offset = step, 0

    def back(self):
        self.search = ""
        self.step, self.offset = self.history.pop()

    def choose_category(self, category):
        if category not in smart_support.PUBLIC_CATEGORIES:
            raise ValueError("Откройте актуальное меню поддержки.")
        self.data = {"category": category}
        self.payment, self.files, self.key_label = {}, {}, ""
        if category == "connection":
            profile = smart_support.options(self.user_id)["profile"]
            self.data.update({k: profile[k] for k in FIELDS if profile.get(k)})
            self.go("profile" if any(self.data.get(k) for k in FIELDS) else self.next_field)
        elif category == "idea":
            self.go("idea")
        else:
            self.go("payments")

    def choose_payment(self, payment, *, internal=False):
        self.files.clear()
        self.data = {"category": self.category}
        self.payment, self.key_label = payment, ""
        if payment:
            self.data["payment_id"] = payment["payment_id"]
        elif internal:
            self.data["internal"] = True
        if payment.get("recent") and self.category != "refund":
            self.go("recent")
        else:
            self.after_warning()

    def after_warning(self):
        if self.category in ("refund", "renewal"):
            key_id = self.payment.get("key_id")
            if not key_id:
                self.go("keys")
                return
            self.data["key_id"] = key_id
            keys = smart_support.options(self.user_id)["keys"]
            self.key_label = next((k["label"] for k in keys if k["key_id"] == key_id), f"#{key_id}")
        self.after_key()

    def after_key(self):
        if self.category == "refund":
            self.go("reason")
        else:
            self.request_proof()

    def request_proof(self):
        has_proof = self.payment.get("verified_debit") or self.reuse_receipt or "receipt" in self.files
        self.go("review" if has_proof else "receipt")

    def set_field(self, name, value):
        value = " ".join(value.split())
        if not value or len(value) > 100:
            raise ValueError("Введите значение длиной от 1 до 100 символов.")
        if name == "program" and value != self.data.get(name):
            self.files.clear()
            self.data.pop("skip_ping", None)
        self.data[name] = value
        self.go(self.next_field or "profile")

    def use_file(self, name, media, caption=""):
        if name == "ping":
            self.data.pop("skip_ping", None)
        self.files[name] = media
        if caption:
            self.data["text"] = caption
        self.after_attachment(name)

    def after_attachment(self, name):
        if self.history[-1][0] == "review":
            self.back()
        else:
            self.go("settings" if name == "ping" and not self.files.get("settings") else "review")

    def choose(self, action, value):
        """Вызывается только для кнопок текущего экрана, сохранённых в FSM."""
        if action == "back":
            self.back()
        elif action == "page":
            self.offset = value
        elif action == "reset_search":
            self.search, self.offset = "", 0
        elif action == "category":
            self.choose_category(value)
        elif action == "go":
            self.go(value)
        elif action == "keep":
            self.use_file(self.step, self.files[self.step])
        elif action == "skip_ping" and self.step == "ping":
            self.files.pop("ping", None)
            self.data["skip_ping"] = True
            self.after_attachment("ping")
        elif action == "payment":
            self.choose_payment(value)
        elif action == "unknown":
            self.choose_payment({}, internal=value)
        elif action == "continue":
            self.data["acknowledge_recent"] = True
            self.after_warning()
        elif action == "key":
            self.data.pop("key_id", None)
            self.key_label = "Нет в списке"
            if value:
                self.data["key_id"] = value["key_id"]
                self.key_label = value["label"]
            self.after_key()
        elif action == "reason":
            self.data["reason"] = value
            self.request_proof()
        elif action == "field":
            self.set_field(self.step, value)
        elif action == "clear_text":
            self.data.pop("text", None)
