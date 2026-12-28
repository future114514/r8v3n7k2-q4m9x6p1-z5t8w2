"""Monthly 3D free-print coupon selection.

The public freePrint page exposes two mutually-exclusive monthly choices.  We
query the official eligibility endpoint first, prefer the multi-material
(higher-value) coupon, and fall back to the X-resin coupon only when the former
is explicitly unavailable.  No cookies, tokens, or raw responses are retained.
"""
from copy import deepcopy
from datetime import date
import os
import re

import requests


# Monthly 3D coupon component. Each run establishes a separate
# jlc-3dp.cn CAS session before querying eligibility.
ENABLED = True
SPECIAL_CLAIM_DATES = frozenset({"2026-12-27", "2026-12-28"})
HIGH_VALUE_ONLY_DATES = frozenset({"2026-12-27", "2026-12-28"})


PAGE_URL = os.getenv("THREE_D_COUPON_PAGE_URL", "").strip()
CAS_ORIGIN = "https://passport.jlc.com"
THREE_D_ORIGIN = "https://www.jlc-3dp.cn"
THREE_D_APP_ID = "JLC_3DP"
THREE_D_LOGIN_PATH = "/3dpportal/login/login-by-code"
STATUS_PATH = "/3dp/coupon/enableReceiveFreeNew"
CLAIM_PATH = "/3dp/coupon/receiveCoupons"
HIGH_VALUE_CODE = "FREE_NEW_MULTI_MATERIAL"
X_RESIN_CODE = "FREE_NEW_X_MATERIAL"
SUPPORTED_GROUP_RE = re.compile(r"(?:(?:old|wudi|new|ld|yyy|ll|zh)(?:[1-9]|1[0-9]|20)|newtest)$")
TERMINAL_HINTS = (
    "已领取", "领取过", "不可重复", "本月", "当月", "资格不足", "不满足",
    "不可领取", "无法领取", "额度不足", "已抢完", "已领完", "活动结束",
)
AUTH_HINTS = ("请先登录", "未登录", "登录失效", "登录已过期", "无登录信息")
HIGH_FALLBACK_HINTS = ("资格不足", "不满足", "不可领取", "无法领取")


def _date_part(value) -> str:
    match = re.search(r"\d{4}-\d{2}-\d{2}", str(value or ""))
    return match.group(0) if match else ""


def scheduled(task_date, group_code: str) -> bool:
    """Run on the first day of each month for every configured daily group."""
    if not ENABLED:
        return False
    try:
        day = date.fromisoformat(_date_part(task_date))
    except ValueError:
        return False
    group = str(group_code or "").strip().lower()
    day_matches = day.day == 1 or day.isoformat() in SPECIAL_CLAIM_DATES
    return day_matches and (group == "test" or bool(SUPPORTED_GROUP_RE.fullmatch(group)))


def empty_result(task_date="", group_code="") -> dict:
    required = scheduled(task_date, group_code)
    return {
        "required": required,
        "attempted": False,
        "complete": not required,
        "status": "待领取" if required else "非每月1日或当前组不适用",
        "choice": "none",
        "coupon_name": "",
        "month": _date_part(task_date)[:7],
        "wechat_required": False,
        "retryable": required,
        "detail": "",
    }


def safe_result(value, task_date="", group_code="") -> dict:
    result = empty_result(task_date, group_code)
    if isinstance(value, dict):
        for key in result:
            if key in value:
                result[key] = deepcopy(value[key])
    # Date/group gates are canonical; stale results cannot create a task.
    result["required"] = scheduled(task_date, group_code)
    result["month"] = _date_part(task_date)[:7]
    if not result["required"]:
        result.update(complete=True, retryable=False, status="非每月1日或当前组不适用")
    return result


def component_complete(value, task_date="", group_code="") -> bool:
    result = safe_result(value, task_date, group_code)
    return not result["required"] or bool(result.get("complete")) or not bool(result.get("retryable"))


def _text(payload) -> str:
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("message") or payload.get("msg") or payload.get("detail") or "").strip()


def _success(payload) -> bool:
    if not isinstance(payload, dict):
        return False
    return payload.get("code") in (0, 200, "0", "200") and payload.get("success") is not False


def _open_3d_session(page):
    """Return a jlc-3dp.cn requests session, or (None, reason).

    A None session with an empty reason means the lightweight unit-test page has
    no browser context; execute() then uses the legacy page fallback.
    """
    context = getattr(page, "context", None)
    if context is None:
        return None, ""
    try:
        browser_cookies = context.cookies()
    except Exception:
        return None, "browser cookies unavailable"
    cookie_map = {
        str(cookie.get("name")): str(cookie.get("value") or "")
        for cookie in browser_cookies
        if cookie.get("name")
    }
    headers = {
        "accept": "application/json, text/plain, */*",
        "content-type": "application/json",
        "origin": "https://www.jlc.com",
        "referer": "https://www.jlc.com/",
        "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
    }
    if cookie_map.get("SANWEIHOU_SESSION_ID"):
        session = requests.Session()
        for cookie in browser_cookies:
            name = str(cookie.get("name") or "")
            value = cookie.get("value")
            domain = str(cookie.get("domain") or "")
            if not name or value is None or "jlc-3dp.cn" not in domain:
                continue
            session.cookies.set(
                name,
                str(value),
                domain=domain,
                path=str(cookie.get("path") or "/"),
            )
        if session.cookies:
            session.headers.update(headers)
            return session, ""
        return None, "3D session cookie incomplete"
    if not cookie_map.get("tgc"):
        return None, "missing passport tgc"
    passport_cookies = {
        name: cookie_map[name]
        for name in ("tgc", "PROD-JLC-CAS-SID", "JSESSIONID")
        if cookie_map.get(name)
    }
    last_error = ""
    for _ in range(2):
        try:
            response = requests.post(
                CAS_ORIGIN + "/api/cas/sso/check-login",
                json={"appId": THREE_D_APP_ID},
                cookies=passport_cookies,
                headers=headers,
                timeout=25,
            )
            payload = response.json()
            auth_code = ((payload.get("data") or {}).get("code")
                         if isinstance(payload, dict) else "") or ""
            if response.status_code != 200 or not auth_code:
                last_error = f"cas={response.status_code}/{payload.get('code') if isinstance(payload, dict) else ''}"
                continue
            session = requests.Session()
            login = session.post(
                THREE_D_ORIGIN + THREE_D_LOGIN_PATH,
                data={"code": auth_code},
                headers={**headers, "content-type": "application/x-www-form-urlencoded"},
                timeout=25,
            )
            login_payload = login.json()
            if login.status_code != 200 or not login_payload.get("success"):
                last_error = f"3d={login.status_code}/{login_payload.get('code') if isinstance(login_payload, dict) else ''}"
                continue
            session.headers.update(headers)
            return session, ""
        except Exception as exc:
            last_error = type(exc).__name__
    return None, last_error or "3D SSO failed"


def _session_post(session, path: str, form: dict):
    headers = {
        "accept": "application/json, text/plain, */*",
        "content-type": "application/x-www-form-urlencoded;charset=UTF-8",
        "origin": THREE_D_ORIGIN,
        "referer": PAGE_URL or (THREE_D_ORIGIN + "/freePrint"),
        "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
    }
    for _ in range(2):
        try:
            response = session.post(
                THREE_D_ORIGIN + path,
                data=form,
                headers=headers,
                timeout=20,
            )
            try:
                payload = response.json()
            except Exception:
                payload = None
            if isinstance(payload, dict):
                return payload
        except Exception:
            pass
    return None


def _session_state(session, code: str):
    return _session_post(session, STATUS_PATH, {"operationPromotionEnum": code})


def _session_claim(session, code: str):
    return _session_post(session, CLAIM_PATH, {"operationPromotionEnum": code})

def _post(page, path: str, form: dict, timeout_ms: int = 20000):
    return page.evaluate(
        """async ({path, form, timeoutMs}) => {
            const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
            const limit = Math.max(Number(timeoutMs) || 20000, 1000);
            const timer = setTimeout(() => {
                if (controller) controller.abort();
            }, limit);
            try {
                const response = await fetch(path, {
                    method: 'POST', credentials: 'include',
                    headers: {'content-type': 'application/x-www-form-urlencoded;charset=UTF-8',
                              'accept': 'application/json, text/plain, */*'},
                    body: new URLSearchParams(form).toString(),
                    signal: controller ? controller.signal : undefined
                });
                const text = await response.text();
                let data = null;
                try { data = JSON.parse(text); } catch (error) {}
                return {ok: response.ok, status: response.status, data};
            } catch (error) {
                return {ok: false, status: 0, data: null};
            } finally {
                clearTimeout(timer);
            }
        }""",
        {"path": path, "form": form, "timeoutMs": timeout_ms},
    )


def _payload(response):
    if not isinstance(response, dict) or not response.get("ok"):
        return None
    return response.get("data") if isinstance(response.get("data"), dict) else None


def _state(page, code: str):
    return _payload(_post(page, STATUS_PATH, {"operationPromotionEnum": code}))


def _already_received(state: dict) -> bool:
    data = state.get("data") if isinstance(state, dict) and isinstance(state.get("data"), dict) else {}
    return bool(data.get("isReceived")) or "已领取" in (_text(state) + _text(data))


def _wechat_required(state: dict) -> bool:
    data = state.get("data") if isinstance(state, dict) and isinstance(state.get("data"), dict) else {}
    return bool(data.get("needWechatBindFlag"))


def _claimable(state: dict) -> bool:
    data = state.get("data") if isinstance(state, dict) and isinstance(state.get("data"), dict) else {}
    try:
        status = int(data.get("receiveStatus"))
    except (TypeError, ValueError):
        status = -1
    return _success(state) and status == 2 and not data.get("needIdentityFlag") and not _wechat_required(state)


def _terminal_message(payload: dict) -> bool:
    text = _text(payload)
    return any(hint in text for hint in TERMINAL_HINTS)


def _claim(page, code: str):
    return _payload(_post(page, CLAIM_PATH, {"operationPromotionEnum": code}))


def execute(page, task_date: str, group_code: str, previous=None) -> dict:
    result = safe_result(previous, task_date, group_code)
    if not result["required"] or result.get("complete") or not result.get("retryable", True):
        return result

    # In production the browser context carries the JLC passport cookie.  Use a
    # direct requests session for the 3D site instead of loading its heavy web
    # page for every account; the page is only a test/legacy fallback.
    direct = getattr(page, "context", None) is not None
    if direct:
        session, login_error = _open_3d_session(page)
        if session is None:
            result.update(
                attempted=True,
                status="3D登录态未建立",
                detail=login_error,
                retryable=False,
            )
            return result
        state_fn = lambda code: _session_state(session, code)
        claim_fn = lambda code: _session_claim(session, code)
        failure_retryable = False
    else:
        if not PAGE_URL:
            result.update(
                status="3D打印券页面地址未配置",
                detail="缺少环境变量 THREE_D_COUPON_PAGE_URL",
                retryable=False,
            )
            return result
        result["attempted"] = True
        try:
            page.goto(PAGE_URL, wait_until="domcontentloaded", timeout=60000)
        except Exception:
            result.update(status="3D打印券页面加载失败", detail="页面加载超时或网络异常", retryable=True)
            return result
        state_fn = lambda code: _state(page, code)
        claim_fn = lambda code: _claim(page, code)
        failure_retryable = True

    result["attempted"] = True
    high = state_fn(HIGH_VALUE_CODE)
    resin = state_fn(X_RESIN_CODE)
    if high is None or resin is None:
        result.update(
            status="3D打印券资格查询失败",
            detail="官方资格接口未完整返回",
            retryable=failure_retryable,
        )
        return result

    if _already_received(high):
        result.update(complete=True, retryable=False, choice="high_value", coupon_name="高价值3D打印券",
                      status="高价值3D打印券本月已领取", detail=_text(high))
        return result
    if _already_received(resin):
        result.update(complete=True, retryable=False, choice="x_resin", coupon_name="X树脂免费打印券",
                      status="X树脂免费打印券本月已领取", detail=_text(resin))
        return result
    if not _success(high) or not _success(resin):
        detail = _text(high) or _text(resin) or "官方资格接口未确认成功"
        status = "3D登录态未建立" if any(hint in detail for hint in AUTH_HINTS) else "3D打印券资格查询失败"
        result.update(status=status, detail=detail, retryable=failure_retryable)
        return result

    # A WeChat-binding requirement is an account terminal state, per policy.
    if _wechat_required(high) or (_claimable(high) is False and _wechat_required(resin)):
        result.update(complete=True, retryable=False, wechat_required=True,
                      status="需绑定微信，已跳过", detail="账号未满足微信绑定要求，未提交领取")
        return result

    choices = []
    if _claimable(high):
        choices.append((HIGH_VALUE_CODE, "high_value", "高价值3D打印券"))
    # Only fall back after the official high-value state explicitly says it is unavailable.
    # The one-off Dec 27 run is strictly for the high-value coupon.
    if (not _claimable(high) and _claimable(resin)
            and _date_part(task_date) not in HIGH_VALUE_ONLY_DATES):
        choices.append((X_RESIN_CODE, "x_resin", "X树脂免费打印券"))

    if not choices:
        detail = _text(high) or _text(resin) or "本月无可领取的3D打印券"
        result.update(complete=True, retryable=False, status="本月无可领取3D打印券", detail=detail)
        return result

    code, choice, name = choices[0]
    claimed = claim_fn(code)
    if claimed is None:
        result.update(
            status="3D打印券领取结果未知",
            detail="领取接口未返回可确认结果",
            retryable=failure_retryable,
        )
        return result
    if _success(claimed):
        result.update(complete=True, retryable=False, choice=choice, coupon_name=name,
                      status=f"{name}领取成功", detail=_text(claimed))
        return result
    if _terminal_message(claimed):
        # A high-value qualification rejection may still allow the X-resin choice.
        claim_text = _text(claimed)
        may_fallback = any(hint in claim_text for hint in HIGH_FALLBACK_HINTS) and not any(
            hint in claim_text for hint in ("已领取", "领取过", "本月", "当月")
        )
        if choice == "high_value" and may_fallback and _claimable(resin) and not _wechat_required(resin):
            fallback = claim_fn(X_RESIN_CODE)
            if fallback is None:
                result.update(
                    status="X树脂免费打印券领取结果未知",
                    detail="退回领取接口未返回可确认结果",
                    retryable=failure_retryable,
                )
                return result
            if _success(fallback) or _terminal_message(fallback):
                result.update(complete=True, retryable=False, choice="x_resin", coupon_name="X树脂免费打印券",
                              status="X树脂免费打印券领取成功" if _success(fallback) else "X树脂免费打印券本月已处理",
                              detail=_text(fallback))
                return result
        result.update(complete=True, retryable=False, choice=choice, coupon_name=name,
                      status=f"{name}无法领取", detail=_text(claimed))
        return result
    result.update(
        status="3D打印券领取失败",
        detail=_text(claimed) or "官方接口未确认成功",
        retryable=failure_retryable,
    )
    return result

def merge_results(first, second, task_date="", group_code="") -> dict:
    left = safe_result(first, task_date, group_code)
    right = safe_result(second, task_date, group_code)
    def rank(item):
        return (bool(item.get("complete")), not bool(item.get("retryable", True)), bool(item.get("attempted")),
                bool(item.get("coupon_name")))
    return deepcopy(right if rank(right) > rank(left) else left)
