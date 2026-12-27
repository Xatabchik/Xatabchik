"""Client for the «Мой налог» personal cabinet."""

from datetime import datetime, timezone
from decimal import Decimal

import requests

ORIGIN = 'https://lknpd.nalog.ru'


class NalogError(RuntimeError):
    def __init__(self, message, *, status=None, reason=None):
        super().__init__(message)
        self.status = status
        self.reason = reason


class NalogAuthRejected(NalogError):
    """The income request was explicitly rejected before authorization."""


class MoyNalogClient:
    def __init__(self, device_id, session=None):
        self.device = {
            'sourceType': 'WEB',
            'sourceDeviceId': device_id,
            'appVersion': '1.0.0',
            'metaDetails': {'userAgent': 'Mozilla/5.0'},
        }
        self.session = session if session is not None else requests.Session()
        self.session.trust_env = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.session.close()

    def _request(self, method, path, *, body=None, token=None):
        headers = {'Accept': 'application/json', 'Referer': ORIGIN + '/auth/login'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        try:
            with self.session.request(
                method,
                ORIGIN + '/api/v1' + path,
                json=body,
                headers=headers,
                timeout=(5, 12),
                allow_redirects=False,
            ) as response:
                if token and response.status_code == 401:
                    raise NalogAuthRejected(
                        'Cabinet authentication expired', status=401
                    )
                if response.status_code != 200:
                    raise NalogError(
                        f'Cabinet returned HTTP {response.status_code}',
                        status=response.status_code,
                    )
                parsed = response.json()
        except (requests.RequestException, ValueError) as exc:
            # Never include response bodies, tokens, or credential payloads in logs.
            raise NalogError(
                f'Cabinet request failed: {type(exc).__name__}',
                reason=type(exc).__name__,
            ) from None
        if not isinstance(parsed, dict):
            raise NalogError('Unexpected cabinet response')
        return parsed

    def login(self, inn, password):
        return self._request(
            'POST',
            '/auth/lkfl',
            body={'username': inn, 'password': password, 'deviceInfo': self.device},
        )

    def refresh(self, refresh_token):
        return self._request(
            'POST',
            '/auth/token',
            body={'refreshToken': refresh_token, 'deviceInfo': self.device},
        )

    def profile(self, token):
        return self._request('GET', '/user', token=token)

    def register_income(self, token, *, label, amount_kopecks, paid_at):
        # Match the current personal cabinet's standard sale payload: the
        # line has a numeric quantity, the total is text, and ordinary sales
        # use its CASH code (its current enum is CASH/WIRE, not ACCOUNT).
        exact_amount = Decimal(amount_kopecks) / 100
        operation_time = datetime.fromisoformat(paid_at).isoformat(timespec='seconds')
        response = self._request(
            'POST',
            '/income',
            body={
                'operationTime': operation_time,
                'requestTime': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                'services': [
                    {'name': label, 'amount': float(exact_amount), 'quantity': 1}
                ],
                'totalAmount': format(exact_amount, '.2f'),
                'client': {
                    'incomeType': 'FROM_INDIVIDUAL',
                    'contactPhone': None,
                    'displayName': None,
                    'inn': None,
                },
                'paymentType': 'CASH',
                'ignoreMaxTotalIncomeRestriction': False,
            },
            token=token,
        )
        receipt_id = response.get('approvedReceiptUuid')
        if (
            not isinstance(receipt_id, str)
            or not receipt_id.strip()
            or len(receipt_id) > 100
        ):
            raise NalogError('Cabinet did not confirm a receipt identifier')
        return receipt_id
