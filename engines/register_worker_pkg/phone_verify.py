"""注册/验证环节的浏览器手机接码与短信验证码提交。"""
from __future__ import annotations

import inspect
from types import SimpleNamespace

from ._common import *
from .infra import (
    ABOUT_YOU_SUBMIT_LOCKS,
    ABOUT_YOU_SUBMIT_LOCKS_GUARD,
    AUTH_CDN_CACHE_EXTS,
    AUTH_CDN_CACHE_HOST,
    AUTH_CDN_CACHE_MAX_FILE_BYTES,
    AUTH_CDN_CACHE_MAX_MEM_ENTRIES,
    AUTH_CDN_CACHE_TTL_SECONDS,
    AUTH_CDN_STATIC_CACHE,
    AccountFatalError,
    BANDWIDTH_BLOCKED_HOSTS,
    CHATGPT_FRONTEND_BLOCK_HOSTS,
    LOGIN_VERIFICATION_MAX_ATTEMPTS,
    LOGIN_VERIFICATION_RESPONSE_TIMEOUT,
    NeedsLogin,
    NeedsUIFallback,
    PageChannelProbe,
    REGISTRATION_ACCOUNT_PROBE_PATHS,
    REGISTRATION_CAPTURE_CHATGPT_PATHS,
    REGISTRATION_PAGE_ALLOWED_API_PATHS,
    RegistrationReadinessError,
    TurnstileGateError,
    _AuthCdnStaticCache,
    _AuthEndpointObserver,
    _is_cacheable_auth_cdn_asset,
    _redact_auth_diagnostic_text,
    ignore_best_effort_error,
    safe_call,
)


class PhoneVerifyMixin:



    def _acquire_phone_activation(self, provider):
        next_fn = getattr(provider, "next", None)
        if callable(next_fn):
            return next_fn()
        get_num = getattr(provider, "get_phone_number", None)
        if callable(get_num):
            number = get_num()
            if not number:
                return None
            act = getattr(provider, "current_activation", None)
            if act is not None:
                return SimpleNamespace(
                    number=str(number),
                    phone_number=str(number),
                    activation_id=str(getattr(act, "activation_id", "") or ""),
                    activation=act,
                )
            return SimpleNamespace(number=str(number), phone_number=str(number), activation_id="")
        return None

    def _wait_phone_activation_code(self, provider, activation, timeout: int = 90):
        stop_ev = getattr(self, "stop_event", None)
        wait_fn = getattr(provider, "wait_for_code", None)
        if callable(wait_fn):
            try:
                sig = inspect.signature(wait_fn)
                if "stop_event" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    return wait_fn(activation, timeout=timeout, stop_event=stop_ev)
            except (TypeError, ValueError) as exc:
                ignore_best_effort_error(exc, "wait_phone_activation_code.inspect.signature", getattr(self, "log", None))
            return wait_fn(activation, timeout=timeout)
        get_code = getattr(provider, "get_verification_code", None)
        if callable(get_code):
            try:
                sig = inspect.signature(get_code)
                if "stop_event" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    return get_code(timeout=timeout, stop_event=stop_ev)
            except (TypeError, ValueError) as exc:
                ignore_best_effort_error(exc, "wait_phone_activation_code.inspect.signature", getattr(self, "log", None))
            return get_code(timeout=timeout)
        return None

    def _finish_phone_activation(self, provider, activation) -> None:
        finish_fn = getattr(provider, "finish", None)
        if not callable(finish_fn):
            return
        try:
            sig = inspect.signature(finish_fn)
            positional = [
                p for p in sig.parameters.values()
                if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            ]
            if positional:
                finish_fn(activation)
            else:
                finish_fn()
        except TypeError:
            safe_call(finish_fn, context="finish_phone_activation.finish_fn", log_fn=getattr(self, "log", None))
        except Exception as exc:
            ignore_best_effort_error(exc, "finish_phone_activation.inspect.signature", getattr(self, "log", None))

    def _cancel_phone_activation(self, provider, activation) -> None:
        cancel_fn = getattr(provider, "cancel", None)
        if not callable(cancel_fn):
            return
        try:
            sig = inspect.signature(cancel_fn)
            positional = [
                p for p in sig.parameters.values()
                if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            ]
            if positional:
                cancel_fn(activation)
            else:
                cancel_fn()
        except TypeError:
            safe_call(cancel_fn, context="cancel_phone_activation.cancel_fn", log_fn=getattr(self, "log", None))
        except Exception as exc:
            ignore_best_effort_error(exc, "cancel_phone_activation.inspect.signature", getattr(self, "log", None))

    def _handle_phone_continue_if_visible(self, page):
        url = ""
        try:
            url = str(page.url or "")
        except Exception as exc:
            ignore_best_effort_error(exc, "handle_phone_continue_if_visible.str", getattr(self, "log", None))
        if "add-phone" not in url and "phone-verification" not in url:
            if not self._has_register_phone_number_form(page):
                return False
        safe_call(self.log, "[手机] 服务要求电话验证，开始使用手机号池", context="handle_phone_continue_if_visible.self.log")
        provider = self.phone_provider
        if provider is None:
            return False
        last_err = "unknown"
        attempts = 0
        stop_ev = getattr(self, "stop_event", None)
        for attempt in range(1, MAX_PHONE_VERIFICATION_ATTEMPTS + 1):
            check_task_cancelled(stop_ev)
            attempts = attempt
            try:
                activation = self._acquire_phone_activation(provider)
            except TaskCancelledError:
                raise
            except Exception as exc:
                last_err = str(exc)
                break
            if not activation:
                last_err = "手机号池没有可用手机号，无法继续电话验证"
                break
            self.active_register_phone = activation
            verified_ok = False
            local = ""
            need_reset_after_cancel = False
            try:
                check_task_cancelled(stop_ev)
                try:
                    raw_num = str(
                        getattr(activation, "number", "")
                        or getattr(activation, "phone_number", "")
                        or ""
                    )
                    country, local = split_international_phone_for_form(raw_num)
                except Exception as exc:
                    last_err = f"无法识别手机号国际区号: {exc}"
                    continue
                if not local:
                    last_err = "手机号格式为空"
                    continue
                dial_code = country
                if dial_code and not self._select_phone_country(page, dial_code):
                    last_err = f"未能将手机号国家切换为 {dial_code}"
                    continue
                safe_call(self.log, f"[手机] 填写电话验证手机号: {local}", context="handle_phone_continue_if_visible.self.log")
                try:
                    self._fill_register_phone_number(page, local)
                except TaskCancelledError:
                    raise
                except Exception as exc:
                    last_err = str(exc)
                    continue
                if not self._select_sms_delivery_method(page):
                    last_err = "未能将电话验证码发送方式切换为 SMS"
                    continue
                if not self._sync_register_phone_number(page, f"{dial_code}{local}"):
                    last_err = "电话表单未同步完整国际号码"
                    continue
                try:
                    check_task_cancelled(stop_ev)
                    if self._send_register_phone_code_api(page, f"{dial_code}{local}"):
                        self.log("[手机] 已通过接口提交手机号")
                    elif not self._submit_register_phone_number(page, f"{dial_code}{local}"):
                        last_err = "电话表单提交失败"
                        continue
                except TaskCancelledError:
                    raise
                except Exception as exc:
                    last_err = str(exc)
                    continue
                safe_call(getattr(page, "wait_for_load_state", None), "domcontentloaded", timeout=15000, context="handle_phone_continue_if_visible.page.wait_for_load_state", log_fn=getattr(self, "log", None))
                check_task_cancelled(stop_ev)
                try:
                    code = self._wait_phone_activation_code(provider, activation, timeout=90)
                except TaskCancelledError:
                    raise
                except Exception as exc:
                    check_task_cancelled(stop_ev)
                    last_err = f"短信链接未读取到验证码: {exc}"
                    self._classify_and_maybe_reset(page, last_err)
                    continue
                check_task_cancelled(stop_ev)
                code = str(code or "").strip()
                if not code:
                    last_err = "短信链接未读取到验证码"
                    continue
                self._record_registration_stage("code_received")
                try:
                    self.log(f"[手机] 读取到电话验证码: {code[:2]}****")
                except Exception as exc:
                    ignore_best_effort_error(exc, "handle_phone_continue_if_visible.self.log")
                try:
                    ok = self._submit_register_phone_code(page, code)
                    if ok:
                        verified_ok = True
                        safe_call(self.log, "[手机] 已提交电话验证码，继续认证流程", context="handle_phone_continue_if_visible.self.log")
                        return True
                    last_err = "提交电话验证码失败"
                    need_reset_after_cancel = True
                except TaskCancelledError:
                    raise
                except Exception as exc:
                    info = self._classify_phone_verification_failure(exc)
                    if not info.get("retry_allowed"):
                        raise
                    last_err = str(info.get("reason") or str(exc))
                    need_reset_after_cancel = True
            finally:
                if verified_ok:
                    self._finish_phone_activation(provider, activation)
                else:
                    self._cancel_phone_activation(provider, activation)
            check_task_cancelled(stop_ev)
            if need_reset_after_cancel:
                safe_call(self.log, f"[手机] 手机号 {local} 验证不可用，切换下一个: {last_err}", context="handle_phone_continue_if_visible.self.log")
                try:
                    if not self._reset_phone_registration_for_next_number(page):
                        raise RuntimeError(f"手机号验证失败且无法回到号码输入页: {last_err}")
                except RuntimeError:
                    raise
                except Exception as exc:
                    raise RuntimeError(f"手机号验证失败且无法回到号码输入页: {exc}") from exc
        raise RuntimeError(f"手机号验证失败次数过多: {last_err}")

    def _classify_and_maybe_reset(self, page, err_msg):
        info = type(self)._classify_phone_verification_failure(Exception(str(err_msg)))
        if not info.get("retry_allowed"):
            raise RuntimeError(f"停止继续拿号: {err_msg}")
        safe_call(self._reset_phone_registration_for_next_number, page, context="classify_and_maybe_reset.self._reset_phone_registration_for_next_number", log_fn=getattr(self, "log", None))

    @staticmethod
    def _classify_phone_verification_failure(error):
        text = str(error or "").lower()
        if any(h in text for h in ("等待验证码超时", "未读取到验证码", "wait for code", "verification code timeout")):
            return {"error": str(error), "failure_kind": "sms_timeout", "retry_allowed": True, "reason": str(error)}
        if any(h in text for h in ("whatsapp", "不支持 sms", "不支持短信", "sms unsupported", "sms not supported", "does not support sms")):
            return {"error": str(error), "failure_kind": "sms_unsupported", "retry_allowed": False, "reason": str(error)}
        if any(h in text for h in ("fraud_guard", "suspicious behavior from phone numbers")):
            return {"error": str(error), "failure_kind": "fraud_guard", "retry_allowed": False, "reason": str(error)}
        if any(h in text for h in ("already used", "already in use", "已被使用", "已使用", "invalid phone", "unsupported phone", "sendphoneotp 接口失败")):
            return {"error": str(error), "failure_kind": "number_rejected", "retry_allowed": True, "reason": str(error)}
        return {"error": str(error), "failure_kind": "other", "retry_allowed": True, "reason": str(error)}

    def _has_register_phone_number_form(self, page):
        selectors = (
            'input[type="tel"]', 'input[inputmode="tel"]', 'input[name*="phone" i]',
            'input[autocomplete*="tel" i]', 'input[aria-label*="phone" i]',
            'input[aria-label*="手机" i]', 'input[placeholder*="phone" i]',
        )
        try:
            if self._visible_inputs(page, selectors):
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "has_register_phone_number_form.self._visible_inputs", getattr(self, "log", None))
        pred = r"""el => {
                        const meta = [el.type, el.inputMode, el.name, el.id, el.placeholder, el.autocomplete, el.getAttribute('aria-label')]
                            .join(' ')
                            .toLowerCase();
                        return /phone|tel|手机|手機|電話|\+1|\+81/.test(meta);
                    }"""
        try:
            loc = page.locator("input").filter(has=pred)
            cnt = loc.count()
            if cnt > 0:
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "has_register_phone_number_form.filter", getattr(self, "log", None))
        try:
            body = page.locator("body").inner_text(timeout=1000) or ""
            if re.search(r"country|国家|國家|日本|美国|美國|United States", body, flags=re.IGNORECASE):
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "has_register_phone_number_form.inner_text", getattr(self, "log", None))
        return False

    def _click_use_phone_number_continue(self, page):
        js = r"""() => {
                    const visible = el => {
                        if (!el) return false;
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const enabled = el => el && !el.disabled && el.getAttribute('aria-disabled') !== 'true';
                    const candidates = Array.from(document.querySelectorAll('button, a, [role="button"]')).filter(el => visible(el) && enabled(el));
                    const target = candidates.find(el => {
                        const text = `${el.textContent || ''} ${el.getAttribute('aria-label') || ''}`.replace(/\s+/g, ' ').trim();
                        const hasPhone = /使用电话号码|使用電話號碼|電話番号|phone number/i.test(text);
                        const hasContinue = /继续|繼續|続行|continue/i.test(text);
                        return hasPhone && hasContinue;
                    });
                    if (!target) return false;
                    target.scrollIntoView({ block: 'center', inline: 'center' });
                    target.click();
                    return true;
                }"""
        try:
            return bool(page.evaluate(js))
        except Exception:
            return False

    def _select_phone_country(self, page, dial_code):
        dial_code = str(dial_code or "").strip()
        if not dial_code:
            return False
        if not dial_code.startswith("+"):
            dial_code = "+" + dial_code
        country_codes = [dial_code.lstrip("+").upper()]
        if dial_code == "+1":
            country_codes = ["US", "CA", "+1"]
        selection = {"dialCode": dial_code, "countryCodes": country_codes}
        js1 = r"""selection => {
                const visible = el => {
                    if (!el) return false;
                    const r = el.getBoundingClientRect();
                    const s = getComputedStyle(el);
                    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                };
                const setNativeValue = (el, value) => {
                    const desc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
                    if (desc && desc.set) desc.set.call(el, value); else el.value = value;
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                };
                const codes = new Set((selection.countryCodes || []).map(value => String(value).toUpperCase()));
                const dialDigits = String(selection.dialCode || '').replace(/\D/g, '');
                const dialPattern = new RegExp(`(^|[^0-9])\\+?${dialDigits}(?![0-9])`);
                const matchesCountry = el => {
                    const attrs = [el.value, el.getAttribute('data-value'), el.getAttribute('data-country-code')]
                        .map(value => String(value || '').trim().toUpperCase());
                    if (attrs.some(value => codes.has(value))) return true;
                    const text = `${el.textContent || ''} ${el.getAttribute('aria-label') || ''}`.replace(/\s+/g, ' ').trim();
                    return dialPattern.test(text);
                };

                for (const select of Array.from(document.querySelectorAll('select')).filter(visible)) {
                    const matched = Array.from(select.options || []).find(matchesCountry);
                    if (matched) {
                        setNativeValue(select, matched.value);
                        return 'select';
                    }
                }

                const buttons = Array.from(document.querySelectorAll('button, [role="button"], [role="combobox"], [aria-haspopup]')).filter(visible);
                const current = buttons.find(el => {
                    const text = `${el.textContent || ''} ${el.getAttribute('aria-label') || ''}`.replace(/\s+/g, ' ');
                    return el.getAttribute('role') === 'combobox' || /\+\d{1,4}|country|region|国家|國家/i.test(text);
                });
                if (current) {
                    current.scrollIntoView({ block: 'center', inline: 'center' });
                    current.click();
                    return 'opened';
                }
                return '';
            }"""
        try:
            mode = page.evaluate(js1, selection)
        except Exception:
            mode = ""
        if mode == "select":
            return True
        if mode == "opened":
            time.sleep(0.5)
            js2 = r"""selection => {
                    const visible = el => {
                        if (!el) return false;
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const codes = new Set((selection.countryCodes || []).map(value => String(value).toUpperCase()));
                    const dialDigits = String(selection.dialCode || '').replace(/\D/g, '');
                    const dialPattern = new RegExp(`(^|[^0-9])\\+?${dialDigits}(?![0-9])`);
                    const matchesCountry = el => {
                        const attrs = [el.value, el.getAttribute('data-value'), el.getAttribute('data-country-code')]
                            .map(value => String(value || '').trim().toUpperCase());
                        if (attrs.some(value => codes.has(value))) return true;
                        const text = `${el.textContent || ''} ${el.getAttribute('aria-label') || ''}`.replace(/\s+/g, ' ').trim();
                        return dialPattern.test(text);
                    };
                    const options = Array.from(document.querySelectorAll('[role="option"], [role="menuitem"], li, button'))
                        .filter(visible)
                        .filter(matchesCountry)
                        .sort((left, right) => (left.textContent || '').length - (right.textContent || '').length);
                    const target = options[0];
                    if (!target) return false;
                    target.scrollIntoView({ block: 'center', inline: 'center' });
                    target.click();
                    return true;
                }"""
            try:
                if page.evaluate(js2, selection):
                    time.sleep(0.5)
                    # Verify
                    try:
                        m = page.evaluate(js1, selection)
                        if m == "select":
                            return True
                    except Exception as exc:
                        ignore_best_effort_error(exc, "select_phone_country.page.evaluate", getattr(self, "log", None))
                    return True
            except Exception as exc:
                ignore_best_effort_error(exc, "select_phone_country.page.evaluate", getattr(self, "log", None))
        try:
            body = (page.locator("body").inner_text(timeout=1000) or "")
            if dial_code in body:
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "select_phone_country.inner_text", getattr(self, "log", None))
        safe_call(self.log, f"未能确认手机号国家已切换为 {dial_code}", context="select_phone_country.self.log")
        return False

    def _select_sms_delivery_method(self, page):
        js = """() => {
                const setNativeValue = (el, value) => {
                    const desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
                    if (desc && desc.set) desc.set.call(el, value); else el.value = value;
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                };
                const smsRadio = document.querySelector('input[type="radio"][value="sms" i]');
                if (smsRadio && !smsRadio.checked) smsRadio.click();
                const channel = document.querySelector('input[name="channel"]');
                if (channel && String(channel.value || '').toLowerCase() !== 'sms') setNativeValue(channel, 'sms');
                const hasSmsControl = Boolean(smsRadio || channel);
                return Boolean(hasSmsControl && (!smsRadio || smsRadio.checked) && (!channel || String(channel.value || '').toLowerCase() === 'sms'));
            }"""
        try:
            ok = bool(page.evaluate(js))
        except Exception:
            return False
        try:
            if ok:
                self.log("[手机] 已确认短信发送方式为 SMS")
            else:
                self.log("[手机] 未能确认短信发送方式为 SMS")
        except Exception as exc:
            ignore_best_effort_error(exc, "select_sms_delivery_method.self.log", getattr(self, "log", None))
        return ok

    def _fill_register_phone_number(self, page, local_number):
        selectors = (
            'input[type="tel"]', 'input[inputmode="tel"]', 'input[inputmode="numeric"]',
            'input[name*="phone" i]', 'input[autocomplete*="tel" i]',
            'input[aria-label*="phone" i]', 'input[aria-label*="手机" i]',
            'input[placeholder*="phone" i]',
        )
        targets = self._visible_inputs(page, selectors)
        if not targets:
            raise RuntimeError("未找到手机号输入框")
        if not self._force_fill_locator(targets[0], str(local_number)):
            raise RuntimeError("手机号输入框填写失败")
        return True

    def _sync_register_phone_number(self, page, phone_number):
        full = re.sub(r"\D+", "", str(phone_number or ""))
        if not full.startswith("+"):
            full = "+" + full
        js = """phoneNumber => {
                const hidden = document.querySelector('input[name="phoneNumber"]');
                if (!hidden) return false;
                const desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
                if (desc && desc.set) desc.set.call(hidden, phoneNumber); else hidden.value = phoneNumber;
                hidden.dispatchEvent(new Event('input', { bubbles: true }));
                hidden.dispatchEvent(new Event('change', { bubbles: true }));
                return hidden.value === phoneNumber;
            }"""
        try:
            return bool(page.evaluate(js, full))
        except Exception:
            return False

    def _submit_register_phone_number(self, page, phone_number):
        full = re.sub(r"\D+", "", str(phone_number or ""))
        if not full.startswith("+"):
            full = "+" + full
        js = r"""phoneNumber => {
                const visible = el => {
                    if (!el) return false;
                    const rect = el.getBoundingClientRect();
                    const style = getComputedStyle(el);
                    return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
                };
                const setNativeValue = (el, value) => {
                    const descriptor = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
                    if (descriptor && descriptor.set) descriptor.set.call(el, value); else el.value = value;
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                };
                const phoneMeta = el => [
                    el.type,
                    el.inputMode,
                    el.name,
                    el.id,
                    el.placeholder,
                    el.autocomplete,
                    el.getAttribute('aria-label'),
                ].join(' ').toLowerCase();
                const visiblePhone = Array.from(document.querySelectorAll('input'))
                    .find(el => visible(el) && /phone|tel|手机|手機|電話/.test(phoneMeta(el)));
                const visibleForm = visiblePhone ? visiblePhone.closest('form') : null;
                const namedPhones = Array.from(document.querySelectorAll('input[name="phoneNumber"]'));
                let hiddenPhone = visibleForm ? visibleForm.querySelector('input[name="phoneNumber"]') : null;
                if (!hiddenPhone) hiddenPhone = namedPhones.find(el => (el.type || '').toLowerCase() === 'hidden') || namedPhones[0] || null;
                const hiddenForm = hiddenPhone ? hiddenPhone.closest('form') : null;
                const form = visibleForm || hiddenForm;
                const snapshot = {
                    submitted: false,
                    reason: '',
                    visibleValue: visiblePhone ? String(visiblePhone.value || '') : '',
                    hiddenValue: '',
                    formPhoneNumber: '',
                    channelValue: '',
                    sameForm: Boolean(form && (!visibleForm || !hiddenForm || visibleForm === hiddenForm)),
                    submitText: '',
                };
                if (!visiblePhone) {
                    snapshot.reason = 'visible phone input missing';
                    return snapshot;
                }
                if (!hiddenPhone) {
                    snapshot.reason = 'phoneNumber input missing';
                    return snapshot;
                }
                if (!form || !snapshot.sameForm) {
                    snapshot.reason = 'phone inputs do not share one form';
                    return snapshot;
                }

                setNativeValue(hiddenPhone, phoneNumber);
                hiddenPhone = form.querySelector('input[name="phoneNumber"]') || hiddenPhone;
                const smsRadio = form.querySelector('input[type="radio"][value="sms" i]');
                if (smsRadio && !smsRadio.checked) smsRadio.click();
                let channel = form.querySelector('input[name="channel"]');
                if (channel && String(channel.value || '').toLowerCase() !== 'sms') {
                    setNativeValue(channel, 'sms');
                    channel = form.querySelector('input[name="channel"]') || channel;
                }

                const formData = new FormData(form);
                snapshot.visibleValue = String(visiblePhone.value || '');
                snapshot.hiddenValue = String(hiddenPhone.value || '');
                snapshot.formPhoneNumber = String(formData.get('phoneNumber') || '');
                snapshot.channelValue = String(formData.get('channel') || (smsRadio && smsRadio.checked ? 'sms' : '')).toLowerCase();
                if (!snapshot.visibleValue.replace(/\D/g, '')) {
                    snapshot.reason = 'visible phone input is empty';
                    return snapshot;
                }
                if (snapshot.hiddenValue !== phoneNumber || snapshot.formPhoneNumber !== phoneNumber) {
                    snapshot.reason = 'phoneNumber is not synchronized in FormData';
                    return snapshot;
                }
                if (snapshot.channelValue !== 'sms') {
                    snapshot.reason = 'delivery channel is not sms';
                    return snapshot;
                }

                const submit = Array.from(form.querySelectorAll('button, input[type="submit"]')).find(el => {
                    if (!visible(el) || el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
                    return el.tagName === 'INPUT' || !el.hasAttribute('type') || String(el.type || '').toLowerCase() === 'submit';
                });
                if (!submit) {
                    snapshot.reason = 'phone form submit button missing';
                    return snapshot;
                }
                snapshot.submitText = String(submit.textContent || submit.value || '').replace(/\s+/g, ' ').trim();
                submit.scrollIntoView({ block: 'center', inline: 'center' });
                submit.focus();
                if (typeof form.requestSubmit === 'function') form.requestSubmit(submit); else submit.click();
                snapshot.submitted = true;
                return snapshot;
            }"""
        try:
            snapshot = page.evaluate(js, full)
        except Exception:
            snapshot = None
        if not isinstance(snapshot, dict):
            safe_call(self.log, "[手机] 电话表单提交未返回状态", context="submit_register_phone_number.self.log")
            return False
        try:
            visible = str(snapshot.get("visibleValue") or "-")
            hidden = str(snapshot.get("hiddenValue") or snapshot.get("formPhoneNumber") or "-")
            channel = str(snapshot.get("channelValue") or "-")
            same = bool(snapshot.get("sameForm"))
            submitted = bool(snapshot.get("submitted"))
            self.log(f"[手机] 提交前表单状态: visible={visible}, phoneNumber={hidden}, channel={channel}, same_form={same} submitted={submitted}")
        except Exception as exc:
            ignore_best_effort_error(exc, "submit_register_phone_number.str", getattr(self, "log", None))
        if not snapshot.get("submitted"):
            reason = str(snapshot.get("reason") or "unknown")
            safe_call(self.log, f"[手机] 电话表单未提交: {reason}", context="submit_register_phone_number.self.log")
            return False
        safe_call(getattr(page, "wait_for_load_state", None), "domcontentloaded", timeout=10000, context="submit_register_phone_number.page.wait_for_load_state", log_fn=getattr(self, "log", None))
        return True

    def _send_register_phone_code_api(self, page, phone_number):
        full = re.sub(r"\D+", "", str(phone_number or ""))
        if not full.startswith("+"):
            full = "+" + full
        js = """async ({phoneNumber}) => {
                const resp = await fetch('/api/accounts/add-phone/send', {
                    method: 'POST',
                    credentials: 'include',
                    headers: {
                        accept: 'application/json',
                        'content-type': 'application/json',
                        origin: 'https://auth.openai.com',
                        referer: 'https://auth.openai.com/add-phone',
                    },
                    body: JSON.stringify({ phone_number: phoneNumber, channel: 'sms' }),
                });
                const text = await resp.text();
                let data = null;
                try { data = JSON.parse(text); } catch (_) {}
                return { ok: resp.ok, status: resp.status, text, data };
            }"""
        try:
            resp = page.evaluate(js, {"phoneNumber": full})
        except Exception as exc:
            raise RuntimeError(f"SendPhoneOtp 接口失败: {exc}") from exc
        if not isinstance(resp, dict):
            raise RuntimeError("SendPhoneOtp 接口未返回状态")
        if not resp.get("ok"):
            text = str(resp.get("text") or "")[:800]
            status = resp.get("status")
            raise RuntimeError(f"SendPhoneOtp 接口失败: HTTP {status} {text}")
        data = resp.get("data") or {}
        continue_url = data.get("continue_url") or ""
        if continue_url:
            safe_call(getattr(page, "evaluate", None), "(payload) => { location.href = payload.url; }", {"url": continue_url}, context="send_register_phone_code_api.page.evaluate", log_fn=getattr(self, "log", None))
        return True

    def _looks_like_register_phone_code_page(self, page):
        try:
            body = page.locator("body").inner_text(timeout=1000) or ""
        except Exception:
            return False
        text = re.sub(r"\s+", " ", body)
        has_phone = re.search(r"短信|SMS|text message|手机号|手機|電話|phone number|\+\d", text, flags=re.IGNORECASE)
        has_code = re.search(r"验证码|驗證碼|コード|code|6[- ]?digit|verification", text, flags=re.IGNORECASE)
        has_email = re.search(r"email|邮件|郵件|邮箱|電子メール", text, flags=re.IGNORECASE)
        return bool(has_phone and has_code) or (bool(has_code) and not has_email and re.search(r"短信|SMS|text message|phone", text, flags=re.IGNORECASE))

    def _register_phone_code_inputs(self, page):
        selectors = (
            'input[autocomplete="one-time-code"]', 'input[name="code"]',
            'input[aria-label*="code" i]', 'input[placeholder*="code" i]',
            'input[aria-label*="验证码" i]', 'input[placeholder*="验证码" i]',
            'input[inputmode="numeric"]',
        )
        try:
            targets = self._visible_inputs(page, selectors)
        except Exception:
            targets = []
        if targets:
            return targets[:6]
        pred = r"""el => {
                            const meta = [el.type, el.inputMode, el.name, el.id, el.placeholder, el.autocomplete, el.getAttribute('aria-label')]
                                .join(' ')
                                .toLowerCase();
                            const maxLength = Number(el.maxLength || 0);
                            if (/phone|tel|手机|手機|電話|\+1|\+81/.test(meta)) return false;
                            return maxLength > 0 && maxLength <= 8;
                        }"""
        try:
            loc = page.locator("input").filter(has=pred)
            cnt = min(loc.count(), 6)
            out2 = []
            for i in range(cnt):
                try:
                    item = loc.nth(i)
                    if item.is_visible():
                        out2.append(item)
                except Exception:
                    continue
            return out2
        except Exception:
            return []

    def _wait_after_register_phone_code_submit(self, page, timeout):
        deadline = time.time() + float(timeout or 30)
        while time.time() < deadline:
            url = ""
            try:
                url = str(page.url or "")
            except Exception as exc:
                ignore_best_effort_error(exc, "wait_after_register_phone_code_submit.str", getattr(self, "log", None))
            if "about-you" in url or "password" in url:
                return True
            if not self._looks_like_register_phone_code_page(page):
                return True
            time.sleep(1)
        raise RuntimeError(f"手机验证码提交后仍停留在短信验证页: {url}")

    def _wait_for_register_phone_code_form(self, page, timeout):
        deadline = time.time() + float(timeout or 30)
        while time.time() < deadline:
            if self._looks_like_register_phone_code_page(page):
                return True
            if self._register_phone_code_inputs(page):
                return True
            time.sleep(1)
        summary = self._auth_page_debug_summary(page) if hasattr(self, "_auth_page_debug_summary") else ""
        raise RuntimeError(f"提交手机号后未进入短信验证码页: {summary}")

    def _submit_register_phone_code(self, page, code):
        cleaned = str(code or "").strip()
        if not cleaned:
            return False

        # Prefer single-shot API validation to avoid double-submitting a one-time OTP.
        api_unavailable = False
        try:
            if self._validate_register_phone_code_api(page, cleaned):
                safe_call(self.log, "[手机] 已通过接口提交电话验证码", context="submit_register_phone_code.self.log")
                safe_call(getattr(page, "wait_for_load_state", None), "domcontentloaded", timeout=30000, context="submit_register_phone_code.page.wait_for_load_state", log_fn=getattr(self, "log", None))
                return True
        except Exception as exc:
            err_text = str(exc or "")
            # Explicit HTTP 4xx rejection from OpenAI OTP endpoint (except 404/405 endpoint drift)
            # means the OTP itself was rejected; do not double-submit via UI click.
            m = re.search(r"HTTP\s+(\d{3})", err_text)
            status_code = int(m.group(1)) if m else 0
            if 400 <= status_code < 500 and status_code not in (404, 405):
                try:
                    self.log(f"[手机] 接口校验电话验证码被拒绝: {err_text[:200]}")
                except Exception as ignored_exc:
                    ignore_best_effort_error(ignored_exc, "submit_register_phone_code.self.log")
                return False
            api_unavailable = True

        if not api_unavailable:
            return False

        # Fallback to browser form submission only when the direct API call could not complete.
        targets = self._register_phone_code_inputs(page)
        if not targets:
            raise RuntimeError("页面未找到手机验证码输入框")
        try:
            filled = self._force_fill_locator(targets[0], cleaned)
            if filled is False:
                return False
        except Exception:
            return False
        clicked = self._click_continue(page)
        if clicked is False:
            return False
        safe_call(getattr(page, "wait_for_load_state", None), "domcontentloaded", timeout=30000, context="submit_register_phone_code.page.wait_for_load_state", log_fn=getattr(self, "log", None))
        try:
            return bool(self._wait_after_register_phone_code_submit(page, timeout=30))
        except Exception as exc:
            safe_call(self.log, f"[手机] 电话验证码提交未通过: {exc}", context="submit_register_phone_code.self.log")
            return False

    def _validate_register_phone_code_api(self, page, code):
        js = """async ({code}) => {
                const resp = await fetch('/api/accounts/phone-otp/validate', {
                    method: 'POST',
                    credentials: 'include',
                    headers: {
                        accept: 'application/json',
                        'content-type': 'application/json',
                        origin: 'https://auth.openai.com',
                        referer: 'https://auth.openai.com/phone-verification',
                    },
                    body: JSON.stringify({ code }),
                });
                const text = await resp.text();
                let data = null;
                try { data = JSON.parse(text); } catch (_) {}
                return { ok: resp.ok, status: resp.status, text, data };
            }"""
        try:
            resp = page.evaluate(js, {"code": str(code)})
        except Exception as exc:
            raise RuntimeError(f"PhoneOtpValidate 接口失败: {exc}") from exc
        if not isinstance(resp, dict):
            raise RuntimeError("PhoneOtpValidate 接口未返回状态")
        if not resp.get("ok"):
            text = str(resp.get("text") or "")[:800]
            status = resp.get("status")
            raise RuntimeError(f"PhoneOtpValidate 接口失败: HTTP {status} {text}")
        data = resp.get("data") or {}
        continue_url = data.get("continue_url") or ""
        if continue_url:
            safe_call(getattr(page, "evaluate", None), "(payload) => { location.href = payload.url; }", {"url": continue_url}, context="validate_register_phone_code_api.page.evaluate", log_fn=getattr(self, "log", None))
        return True

    def _reset_phone_registration_for_next_number(self, page):
        try:
            page.go_back(wait_until="domcontentloaded", timeout=15000)
        except Exception:
            try:
                page.reload(wait_until="domcontentloaded", timeout=30000)
            except Exception:
                return False
        try:
            deadline = time.time() + 10
            while time.time() < deadline:
                if self._has_register_phone_number_form(page):
                    return True
                time.sleep(0.5)
        except Exception as exc:
            ignore_best_effort_error(exc, "reset_phone_registration_for_next_number.time.time", getattr(self, "log", None))
        return False
