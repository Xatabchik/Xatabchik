"""Движения реферального баланса. История не участвует в расчёте заработка."""
import logging
import math
import sqlite3
import uuid


def initialize(conn):
    # У комиссий, заявок и переводов уже есть собственные журналы. Сохраняем
    # отдельно только движения, которые раньше не имели надёжного журнала.
    conn.execute("""CREATE INDEX IF NOT EXISTS idx_referral_transfers ON transactions(user_id, created_date)
        WHERE lower(payment_method) IN ('referraltransfer','referral_transfer')""")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='referral_balance_changes'").fetchone():
        return
    conn.execute("""CREATE TABLE referral_balance_changes (
        id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, kind TEXT NOT NULL,
        amount REAL NOT NULL CHECK(amount != 0), created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    conn.execute("CREATE INDEX idx_referral_changes_owner ON referral_balance_changes(user_id, created_at)")
    # Только при переходе: далее фиксируем списание в момент изменения баланса,
    # даже если выдача услуги не завершится и потребуется возврат.
    conn.execute("""INSERT INTO referral_balance_changes(user_id,kind,amount,created_at)
        SELECT user_id,'spend',-amount_rub,datetime(created_date) FROM transactions
        WHERE lower(payment_method) IN ('referralbalance','referral_balance')
          AND lower(status) IN ('paid','success','succeeded','completed')
          AND typeof(amount_rub) IN ('real','integer') AND amount_rub>0 AND datetime(created_date) IS NOT NULL
        ORDER BY rowid""")


def record(conn, user_id, kind, delta):
    """Записывается той же транзакцией, которая изменила баланс."""
    if delta:
        conn.execute("INSERT INTO referral_balance_changes(user_id,kind,amount) VALUES (?,?,?)",
                     (user_id, kind, delta))


def transfer_to_main(user_id, amount, username):
    """Списание, зачисление и запись перевода либо проходят вместе, либо отменяются."""
    from . import database

    if not math.isfinite(amount) or amount <= 0:
        return False
    try:
        with sqlite3.connect(database.DB_FILE, timeout=15) as conn:
            result = conn.execute("""UPDATE users SET referral_balance=referral_balance-?,
                balance=COALESCE(balance,0)+? WHERE telegram_id=? AND referral_balance>=?""",
                (amount, amount, user_id, amount))
            if result.rowcount != 1:
                return False
            conn.execute("""INSERT INTO transactions
                (username,payment_id,user_id,status,amount_rub,payment_method,metadata)
                VALUES (?,?,?,'paid',?,'ReferralTransfer','{"action":"referral_transfer"}')""",
                (username, str(uuid.uuid4()), user_id, amount))
        return True
    except sqlite3.Error:
        logging.exception("Не удалось перевести реферальные средства на основной баланс")
        return False


# Заявка резервирует деньги при создании. Подтверждение меняет только статус:
# отрицательную транзакцию referral_payout второй раз в историю не включаем.
HISTORY_SQL = """
    WITH operations AS (
        SELECT amount,kind,created_at,base_amount,percentage,level_name,
               'completed' AS status,NULL AS request_id,NULL AS method_type,NULL AS processed_at,
               1 AS source,rowid AS seq
        FROM referral_rewards WHERE referrer_id=?1
        UNION ALL
        SELECT amount,kind,created_at,NULL,NULL,NULL,'completed',NULL,NULL,NULL,2,id
        FROM referral_balance_changes WHERE user_id=?1
        UNION ALL
        SELECT -amount_rub,'transfer',created_date,NULL,NULL,NULL,'completed',NULL,NULL,NULL,3,rowid
        FROM transactions WHERE user_id=?1 AND lower(payment_method) IN ('referraltransfer','referral_transfer')
            AND lower(status) IN ('paid','success','succeeded','completed') AND amount_rub>0
        UNION ALL
        SELECT -amount,'withdrawal',created_at,NULL,NULL,NULL,status,id,method_type,processed_at,4,id
        FROM referral_withdrawal_requests WHERE user_id=?1
        UNION ALL
        SELECT amount,'withdrawal_refund',processed_at,NULL,NULL,NULL,'completed',id,method_type,NULL,5,id
        FROM referral_withdrawal_requests WHERE user_id=?1 AND status='rejected' AND processed_at IS NOT NULL
    )
    SELECT amount,kind,created_at,base_amount,percentage,level_name,status,request_id,method_type,processed_at
    FROM operations ORDER BY created_at DESC,source DESC,seq DESC LIMIT ? OFFSET ?
"""


_TITLES = {
    "purchase": "Покупка реферала", "topup": "Пополнение баланса рефералом",
    "start": "Регистрация реферала", "transfer": "Перевод на основной баланс",
    "spend": "Оплата с реферального баланса", "refund": "Возврат оплаты",
    "withdrawal": "Вывод", "withdrawal_refund": "Возврат отклонённой заявки",
}
_METHODS = {"sbp": "СБП", "card": "Карта", "usdt_trc20": "USDT TRC20"}
_STATUSES = {
    "new": "На рассмотрении", "processing": "В обработке", "paid": "Выплачено",
    "rejected": "Отклонено", "completed": "Выполнено",
}


def describe(item):
    """Единые подписи для Telegram и кабинета, без реквизитов и платёжных ID."""
    if item["kind"] == "admin":
        title = "Начисление администратором" if item["amount"] > 0 else "Списание администратором"
    else:
        title = _TITLES.get(item["kind"], "Реферальное вознаграждение")
    if item["request_id"] is not None:
        method = _METHODS.get(item["method_type"])
        if method:
            title += f" · {method}"
        title += f" · №{item['request_id']}"
    item["title"] = title
    item["status_label"] = _STATUSES.get(item["status"], "Статус неизвестен")
