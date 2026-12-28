"""浏览器账号安全设置子模块：2FA/验证器开通、二维码解码与安全邮箱复验。"""
from __future__ import annotations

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


class SecurityBrowserMfaMixin:
    """浏览器 2FA/QR/TOTP 开通与安全邮箱身份复验辅助方法。"""

    @staticmethod
    def _page_indicates_mfa_enabled(text):
        text = str(text or "").lower()
        hints = (
            'disable multi-factor authentication', 'manage multi-factor authentication',
            'multi-factor authentication is enabled', 'multi-factor authentication is on',
            'disable mfa', 'manage mfa', '多重身份验证已启用', '多因素认证已启用',
            '多要素認証は有効', '多要素認証が有効', '二要素認証は有効',
            'autenticación multifactor está habilitada',
        )
        return any(h in text for h in hints)

    def _mfa_switch_state(self, page):
        """Read the real MFA/authenticator switch state from the settings dialog."""
        js = r"""() => {
                    const visible = el => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
                    };
                    const markers = [
                        'multi-factor authentication', 'multifactor authentication', 'mfa',
                        'authenticator app', 'authenticator', '多重身份验证', '多因素认证',
                        '多要素認証', '二要素認証', '認証アプリ', '验证器应用',
                        '身份验证器应用', 'autenticación multifactor', 'aplicación de autenticación'
                    ];
                    const roots = Array.from(document.querySelectorAll(
                        '[role="dialog"], [data-testid*="settings" i], [data-settings-modal], [class*="settings-modal" i], [class*="settings-dialog" i]'
                    )).filter(visible)
                        .filter(el => String(el.innerText || el.textContent || '').trim().length >= 40)
                        .sort((a, b) => String(a.innerText || '').length - String(b.innerText || '').length);
                    const root = roots[0];
                    if (!root) return null;
                    const controls = Array.from(root.querySelectorAll('[role="switch"], input[type="checkbox"]')).filter(visible);
                    const states = [];
                    for (const control of controls) {
                        let node = control;
                        let matched = false;
                        for (let depth = 0; node && depth < 5; depth++, node = node.parentElement) {
                            const value = String(node.innerText || node.textContent || control.getAttribute('aria-label') || '')
                                .trim().replace(/\s+/g, ' ').toLocaleLowerCase();
                            if (value.length <= 600 && markers.some(marker => value.includes(marker.toLocaleLowerCase()))) {
                                matched = true;
                                break;
                            }
                        }
                        if (!matched) continue;
                        const aria = String(control.getAttribute('aria-checked') || '').toLocaleLowerCase();
                        const dataState = String(control.getAttribute('data-state') || '').toLocaleLowerCase();
                        const checked = control.matches('input[type="checkbox"]') ? Boolean(control.checked) : false;
                        states.push(aria === 'true' || checked || ['checked', 'on', 'active', 'enabled'].includes(dataState));
                    }
                    if (!states.length) return null;
                    return states.some(Boolean);
                }"""
        try:
            return page.evaluate(js)
        except Exception:
            return None

    @staticmethod
    def _existing_mfa_result():
        return {
            "mfa_status": "already_enabled",
            "mfa_enabled": True,
            "mfa_method": "existing",
            "totp_secret": "",
        }

    def _find_or_click_mfa_entry(self, page, timeout):
        enable_texts = (
            'Enable multi-factor authentication', 'Enable MFA', '启用多重身份验证',
            '启用多因素认证', '多要素認証を有効にする', 'MFA を有効にする', 'Habilitar autenticación multifactor',
        )
        row_markers = (
            'multi-factor authentication', 'multifactor authentication', 'mfa',
            '多重身份验证', '多因素认证', '多要素認証', '二要素認証', 'autenticación multifactor',
        )
        action_markers = ('enable', 'set up', 'turn on', '启用', '设置', '开始', '有効にする', '設定する', 'habilitar', 'configurar')
        ratios = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)
        deadline = time.time() + float(timeout or 30)
        while time.time() < deadline:
            try:
                switch_state = self._mfa_switch_state(page)
                if switch_state:
                    safe_call(self.log, "检测到 MFA/Authenticator 开关已经开启，跳过重复切换", context="find_or_click_mfa_entry.self.log")
                    return "already_enabled"
            except Exception as exc:
                ignore_best_effort_error(exc, "find_or_click_mfa_entry.self._mfa_switch_state", getattr(self, "log", None))
            if self._click_settings_row_action(page, row_markers, action_markers, True):
                return "clicked"
            if self._click_button_by_text(page, enable_texts):
                return "clicked"
            safe_call(self.log, "正在滚动扫描 Security 设置内容，查找 MFA/Authenticator 控件", context="find_or_click_mfa_entry.self.log")
            for r in ratios:
                self._scroll_settings_content(page, r)
                time.sleep(0.5)
                if self._click_settings_row_action(page, row_markers, action_markers, True):
                    return "clicked"
            time.sleep(1)
        return "missing"

    def _open_platform_security(self, page):
        urls = (
            'https://platform.openai.com/settings/profile',
            'https://platform.openai.com/account/security',
        )
        for u in urls:
            try:
                page.goto(u, wait_until="domcontentloaded", timeout=90000)
            except Exception:
                continue
            try:
                if "platform.openai.com" not in str(page.url or ""):
                    continue
            except Exception:
                continue
            safe_call(self.log, "已打开 API Platform Profile Security，继续检查 MFA", context="open_platform_security.self.log")
            section_texts = ('Security', '安全', 'セキュリティ', 'Seguridad')
            if self._click_visible_text_any(page, section_texts):
                time.sleep(0.5)
            body = ""
            try:
                body = (self._security_page_text(page) or "").lower()
            except Exception:
                body = ""
            markers = (
                'multi-factor authentication', 'multifactor authentication', 'authenticator app',
                'log out all', '多重身份验证', '多因素认证', '多要素認証', '二要素認証',
                '認証アプリ', 'すべてログアウト', 'autenticación multifactor',
            )
            if any(m in body for m in markers):
                safe_call(self.log, "已进入 API Platform Profile Security，继续检查 MFA", context="open_platform_security.self.log")
                return True
        return False

    @staticmethod
    def _extract_totp_secret_candidates(values):
        out2 = []
        seen = set()
        for raw in values or []:
            v = str(raw or "")
            v = v.replace(r"\/", "/").replace(r"\u0026", "&").replace(r"\u003d", "=").replace("&amp;", "&")
            for m in re.finditer(r"otpauth://[^\s\"'<>]+", v, flags=re.IGNORECASE):
                cand = m.group(0)
                if cand not in seen:
                    seen.add(cand)
                    out2.append(cand)
            for m in re.finditer(r"(?:secret|setup\s+key|security\s+key|密钥|金鑰|セットアップキー|キー)[^A-Z2-7]{0,30}([A-Z2-7](?:[A-Z2-7\s_-]{6,126}[A-Z2-7]))", v, flags=re.IGNORECASE):
                secret = re.sub(r"[\s_-]+", "", m.group(1))
                if re.fullmatch(r"[A-Z2-7]+", secret) and 16 <= len(secret) <= 128:
                    if secret not in seen:
                        seen.add(secret)
                        out2.append(secret)
        return out2

    def _install_totp_response_capture(self, page):
        """Capture a new enrollment secret from the UI response without assuming an endpoint shape."""

        captured = []

        def on_response(response) -> None:
            try:
                ctype = str(response.headers.get("content-type") or "")
            except Exception:
                ctype = ""
            if "json" not in ctype and "text" not in ctype:
                return
            try:
                body = response.text()
            except Exception:
                return
            for cand in self._extract_totp_secret_candidates([body]):
                if cand not in captured:
                    captured.append(cand)

        safe_call(getattr(page, "on", None), "response", on_response, context="install_totp_response_capture.page.on", log_fn=getattr(self, "log", None))
        return captured

    def _decode_totp_qr_image(self, image_bytes):
        import io
        import logging

        logger = logging.getLogger("register_worker_pkg.security_browser")
        missing_backends: list[str] = []
        decode_errors: list[str] = []

        # 1) Prefer zxingcpp (fastest and most accurate QR decoder)
        try:
            import zxingcpp
            from PIL import Image

            img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            read_multi = getattr(zxingcpp, "read_barcodes", None)
            if callable(read_multi):
                for res in read_multi(img) or []:
                    text = str(getattr(res, "text", "") or "").strip()
                    if text:
                        return text
            else:
                res = zxingcpp.read_barcode(img)
                text = str(getattr(res, "text", "") or "").strip() if res is not None else ""
                if text:
                    return text
        except ImportError:
            missing_backends.append("zxingcpp")
        except Exception as exc:
            decode_errors.append(f"zxingcpp:{type(exc).__name__}")

        # 2) Fallback to OpenCV QRCodeDetector
        try:
            import numpy as np
            from PIL import Image
            import cv2

            img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            arr = np.asarray(img, dtype=np.uint8)
            detector = cv2.QRCodeDetector()
            ok, decoded, _, _ = detector.detectAndDecodeMulti(arr)
            if ok and decoded:
                for d in decoded:
                    if d:
                        return str(d)
        except ImportError:
            missing_backends.append("cv2")
        except Exception as exc:
            decode_errors.append(f"cv2:{type(exc).__name__}")

        # 3) Fallback to pyzbar
        try:
            from pyzbar.pyzbar import decode as pyz_decode
            from PIL import Image

            img = Image.open(io.BytesIO(image_bytes))
            for r in pyz_decode(img):
                if r.data:
                    return r.data.decode("utf-8", errors="replace")
        except ImportError:
            missing_backends.append("pyzbar")
        except Exception as exc:
            decode_errors.append(f"pyzbar:{type(exc).__name__}")

        if len(missing_backends) == 3:
            msg = (
                "[安全设置][WARN] 无法解码 TOTP 二维码：未安装任何二维码解码依赖"
                "（已依次尝试 zxingcpp / cv2 / pyzbar，均缺失）"
            )
            logger.warning(msg)
            safe_call(self.log, msg, context="decode_totp_qr_image.self.log")
        elif decode_errors:
            msg = f"[安全设置][WARN] TOTP 二维码解码未命中（errors={', '.join(decode_errors)}）"
            logger.warning(msg)
            safe_call(self.log, msg, context="decode_totp_qr_image.self.log")
        return ""

    def _totp_secret_from_qr_screenshot(self, page):
        selectors = (
            '[data-testid*="qr" i] img', '[data-testid*="qr" i] canvas', '[data-testid*="qr" i] svg',
            'img[alt*="qr" i]', 'canvas', 'svg',
        )
        for sel in selectors:
            try:
                loc = page.locator(sel)
                cnt = min(loc.count(), 12)
                for i in range(cnt):
                    try:
                        item = loc.nth(i)
                        if not item.is_visible(timeout=500):
                            continue
                        raw = item.screenshot(timeout=5000)
                        code = self._decode_totp_qr_image(raw)
                        if code:
                            cands = self._extract_totp_secret_candidates([code])
                            if cands:
                                return cands[0]
                    except Exception:
                        continue
            except Exception:
                continue
        # Fall back: screenshot of the dialog surface
        for dlg_sel in ('[role="dialog"]', '[data-testid*="settings" i]', '[data-settings-modal]', '[class*="settings-modal" i]'):
            try:
                dlg = page.locator(dlg_sel).first
                if not dlg.is_visible(timeout=500):
                    continue
                raw = dlg.screenshot(full_page=False, timeout=7000)
                code = self._decode_totp_qr_image(raw)
                if code:
                    cands = self._extract_totp_secret_candidates([code])
                    if cands:
                        return cands[0]
            except Exception:
                continue
        return ""

    def _mfa_code_inputs(self, page):
        selectors = (
            'input[autocomplete="one-time-code"]', 'input[data-input-otp]', '[data-input-otp] input',
            'input[inputmode="numeric"]', 'input[name="code"]', 'input[maxlength="6"]',
            'input[placeholder*="6" i]', 'input[placeholder*="code" i]',
        )
        try:
            # A CSS union returns each DOM node once and preserves document order.
            return self._visible_inputs(page, (", ".join(selectors),))
        except Exception:
            return []

    def _submit_mfa_code_form(self, page, code_inputs):
        try:
            first = code_inputs[0] if code_inputs else None
            if first is not None:
                try:
                    form = first.locator("xpath=ancestor::form")
                    submit = form.locator('button[type="submit"], input[type="submit"]').first
                    if submit.is_visible(timeout=700):
                        submit.click(timeout=5000)
                        safe_call(self.log, "已通过 MFA 验证码所属表单提交", context="submit_mfa_code_form.self.log")
                        return True
                except Exception as exc:
                    ignore_best_effort_error(exc, "submit_mfa_code_form.first.locator", getattr(self, "log", None))
        except Exception as exc:
            ignore_best_effort_error(exc, "submit_mfa_code_form.read_first", getattr(self, "log", None))
        js = """() => {
                    const visible = el => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
                    };
                    const inputs = Array.from(document.querySelectorAll(
                        'input[autocomplete="one-time-code"], input[data-input-otp], [data-input-otp] input, input[inputmode="numeric"], input[name="code"], input[maxlength="6"]'
                    )).filter(visible);
                    const input = inputs[inputs.length - 1];
                    if (!input) return false;
                    const form = input.closest('form');
                    if (form && typeof form.requestSubmit === 'function') {
                        form.requestSubmit();
                        return true;
                    }
                    const root = input.closest('[role="dialog"]') || input.parentElement?.parentElement || document;
                    const labels = ['verify', 'continue', 'enable', 'confirm', '検証', '続行', '有効にする', '確認', '验证', '继续', '启用', '确认'];
                    const buttons = Array.from(root.querySelectorAll('button, [role="button"], input[type="submit"]'))
                        .filter(visible)
                        .filter(el => !el.disabled && el.getAttribute('aria-disabled') !== 'true');
                    const button = buttons.find(el => {
                        const text = String(el.textContent || el.getAttribute('aria-label') || el.value || '').trim().toLocaleLowerCase();
                        return el.getAttribute('type') === 'submit' || labels.some(label => text === label || text.includes(label));
                    });
                    if (!button) return false;
                    button.click();
                    return true;
                }"""
        try:
            if page.evaluate(js):
                safe_call(self.log, "已通过 MFA 验证码表单 DOM 提交", context="submit_mfa_code_form.self.log")
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "submit_mfa_code_form.page.evaluate", getattr(self, "log", None))
        try:
            if code_inputs:
                code_inputs[0].press("Enter", timeout=3000)
                safe_call(self.log, "已在 MFA 验证码输入框按 Enter 提交", context="submit_mfa_code_form.self.log")
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "submit_mfa_code_form.press", getattr(self, "log", None))
        return False

    @staticmethod
    def _looks_like_security_email_verification(text, url):
        text = str(text or "").lower()
        url = str(url or "").lower()
        if "email-verification" in url or "email_verification" in url:
            return True
        has_email = any(h in text for h in ('email', 'e-mail', 'mail', 'メール', '邮箱', '郵箱', '电子邮件', 'correo', '@', '受信トレイ', 'inbox'))
        has_code = any(h in text for h in ('verification code', 'security code', 'enter the code', '確認コード', '認証コード', 'コードを入力', '验证码', '驗證碼', 'código'))
        has_identity = any(h in text for h in ('verify your identity', '本人確認', '身份验证', '確認してください'))
        return bool(has_email and (has_code or has_identity))

    def _advance_mfa_identity_gate(self, page):
        texts = (
            'Verify your identity', 'Confirm your identity', 'Send code', 'Send verification code',
            'Continue', 'Next', 'Get started', 'Confirm', '验证身份', '确认身份', '发送验证码',
            '继续', '下一步', '开始', '本人確認', '本人確認を行う', '確認',
        )
        if self._click_visible_text_any(page, texts):
            safe_call(self.log, "已触发 MFA 设置的邮箱身份复验", context="advance_mfa_identity_gate.self.log")
            return True
        selectors = ('[role="dialog"] button[type="submit"]', 'button[type="submit"]')
        for sel in selectors:
            try:
                btn = page.locator(sel).first
                if btn.is_visible(timeout=700):
                    btn.click(timeout=4000)
                    safe_call(self.log, "已提交 MFA 设置的身份复验前置步骤", context="advance_mfa_identity_gate.self.log")
                    return True
            except Exception:
                continue
        return False

    def _handle_security_email_verification_if_visible(self, page, min_timestamp, purpose="账号安全设置"):
        body_text = ""
        try:
            body_text = self._security_page_text(page)
        except Exception:
            body_text = ""
        url = ""
        try:
            url = str(page.url or "")
        except Exception as exc:
            ignore_best_effort_error(exc, "handle_security_email_verification_if_visible.str", getattr(self, "log", None))
        if not self._looks_like_security_email_verification(body_text, url):
            return False
        # Click send-code button if present
        send_texts = (
            'Send code', 'Send verification code', 'Continue', 'Next', '发送验证码', '发送代码',
            '继续', 'コードを送信', '確認コードを送信', 'メールを送信', '続行', '次へ',
            'Enviar código', 'Continuar',
        )
        self._click_visible_text_any(page, send_texts)
        safe_call(self.log, f"{purpose} 需要邮箱验证码，开始读取本次新验证码", context="handle_security_email_verification_if_visible.self.log")
        reader = self.otp_reader or self._new_otp_reader()
        self.otp_reader = reader
        otp_grace = float(getattr(self, "_otp_timestamp_grace_seconds", 30.0) or 30.0)
        try:
            if otp_grace and otp_grace != 30.0:
                code = reader.wait_for_code(
                    float(min_timestamp or 0),
                    timestamp_grace_seconds=otp_grace,
                )
            else:
                code = reader.wait_for_code(float(min_timestamp or 0))
        except Exception:
            return False
        code = str(code or "").strip()
        if not code:
            return False
        selectors = (
            'input[autocomplete="one-time-code"]', 'input[name="code"]', 'input[inputmode="numeric"]',
            'input[maxlength="6"]', 'input[placeholder*="code" i]', 'input[placeholder*="验证码" i]',
        )
        filled = False
        try:
            filled = self._fill_first_visible(page, selectors, code)
        except Exception:
            filled = False
        if not filled:
            return False
        confirm_texts = (
            'Verify', 'Continue', 'Submit', 'Next', '验证', '继续', '提交', '確認', '続行',
            '送信', '次へ', 'Verificar', 'Continuar',
        )
        submitted = False
        if self._click_visible_text_any(page, confirm_texts):
            submitted = True
        else:
            for sel in ('button[type="submit"]', '[role="dialog"] button[type="submit"]'):
                try:
                    btn = page.locator(sel).first
                    if btn.is_visible(timeout=700):
                        btn.click(timeout=4000)
                        submitted = True
                        break
                except Exception:
                    continue
        if not submitted:
            safe_call(self.log, f"{purpose} 邮箱验证码已填写，但未找到确认按钮", context="handle_security_email_verification_if_visible.self.log")
            return False
        safe_call(self.log, f"{purpose} 邮箱验证码已提交", context="handle_security_email_verification_if_visible.self.log")
        time.sleep(2)
        # Detect rejection
        try:
            body2 = (self._security_page_text(page) or "").lower()
            fail_hints = ('incorrect code', 'invalid code', '验证码错误', '確認コードが正しく', 'コードが無効')
            if any(h in body2 for h in fail_hints):
                safe_call(self.log, f"{purpose} 邮箱验证码被页面校验拒绝", context="handle_security_email_verification_if_visible.self.log")
                return False
            if self._looks_like_security_email_verification(body2, str(getattr(page, 'url', '') or '')):
                safe_call(self.log, f"{purpose} 邮箱验证码提交后页面未进入下一步", context="handle_security_email_verification_if_visible.self.log")
                return False
        except Exception as exc:
            ignore_best_effort_error(exc, "handle_security_email_verification_if_visible.lower", getattr(self, "log", None))
        time.sleep(0.5)
        return True

    def _totp_secret_from_page(self, page):
        js1 = """() => {
                    const result = [];
                    const add = value => {
                        value = String(value || '').trim();
                        if (value && value.length <= 1000 && !result.includes(value)) result.push(value);
                    };
                    for (const el of document.querySelectorAll('code, kbd, input, textarea, [data-testid*="secret" i], [aria-label*="secret" i], [aria-label*="key" i]')) {
                        add(el.value);
                        add(el.textContent);
                        for (const name of ['href', 'src', 'data-uri', 'data-url', 'data-secret', 'aria-label', 'value']) add(el.getAttribute(name));
                    }
                    for (const el of document.querySelectorAll('*')) {
                        for (const attr of el.attributes || []) {
                            if (String(attr.value || '').toLocaleLowerCase().includes('otpauth://')) add(attr.value);
                        }
                    }
                    return result;
                }"""
        try:
            values = page.evaluate(js1) or []
        except Exception:
            values = []
        js2 = """async () => {
                    if (!('BarcodeDetector' in window)) return [];
                    const detector = new BarcodeDetector({formats: ['qr_code']});
                    const values = [];
                    for (const node of document.querySelectorAll('img, canvas, video')) {
                        try {
                            const found = await detector.detect(node);
                            for (const item of found) if (item.rawValue) values.push(item.rawValue);
                        } catch (_) {}
                    }
                    return values;
                }"""
        try:
            extra = page.evaluate(js2) or []
            for v in extra:
                if v and v not in values:
                    values.append(v)
        except Exception as exc:
            ignore_best_effort_error(exc, "totp_secret_from_page.page.evaluate", getattr(self, "log", None))
        # Also visible labels near 'secret'
        try:
            body = self._security_page_text(page) or ""
            if body:
                for line in body.splitlines():
                    if any(h in line.lower() for h in ('secret', 'setup key', 'security key', '密钥', '金鑰', 'セットアップキー')):
                        values.append(line)
        except Exception as exc:
            ignore_best_effort_error(exc, "totp_secret_from_page.self._security_page_text", getattr(self, "log", None))
        cands = self._extract_totp_secret_candidates(values)
        if cands:
            # First normalize otpauth to plain secret if possible
            for c in cands:
                if c.startswith("otpauth://"):
                    try:
                        qs = urlparse(c).query
                        params = parse_qs(qs)
                        secret = (params.get("secret") or [""])[0]
                        if secret:
                            return str(secret)
                    except Exception as exc:
                        ignore_best_effort_error(exc, "totp_secret_from_page.urlparse", getattr(self, "log", None))
                return str(c)
        return ""

    def _enable_openai_authenticator_mfa(self, page, current_password=None):
        action_texts = (
            'Authenticator app', 'Authenticator', '验证器应用', '身份验证器应用', '認証アプリ',
            '認証アプリを使用する', 'Aplicación de autenticación',
        )
        row_markers = ('authenticator', '验证器', '身份验证器', '認証アプリ', 'aplicación de autenticación')
        action_markers = ('select', 'choose', 'use', 'set up', '选择', '使用', '设置', '選択', '使用する', '設定', 'seleccionar', 'usar')
        continue_texts = ('Continue', 'Verify', '继续', '验证', '続行', '確認', 'Continuar', 'Verificar')
        manual_key_texts = (
            "Can't scan", 'Can’t scan', 'Cannot scan', "Can't scan the QR code?",
            'Can’t scan the QR code?', 'Enter setup key', 'Enter code manually',
            'Show setup key', 'Use setup key', '无法扫描', '手动输入', '显示密钥',
        )
        next_after_qr_texts = (
            'Continue', 'Next', 'Enter code', "I've scanned the QR code", 'I’ve scanned the QR code',
            '继续', '下一步', '输入验证码', '続行', '次へ', '続ける', '確認コードを入力',
            'QRコードをスキャンしました', 'Continuar', 'Siguiente', 'Introducir código',
        )
        done_texts = ('Verify', 'Continue', 'Enable', 'Confirm', '验证', '继续', '启用', '确认', '検証', '続行', '有効にする', '確認', 'Verificar', 'Continuar', 'Habilitar', 'Confirmar')
        safe_call(self._open_chatgpt_settings_section, page, "Security", context="enable_openai_authenticator_mfa.self._open_chatgpt_settings_section", log_fn=getattr(self, "log", None))
        try:
            page_text = self._security_page_text(page) or ""
        except Exception:
            page_text = ""
        if page_text and self._page_indicates_mfa_enabled(page_text):
            safe_call(self.log, "检测到 MFA/Authenticator 已开启（页面语言判断），跳过重复切换", context="enable_openai_authenticator_mfa.self.log")
            return self._existing_mfa_result()
        try:
            switch_state = self._mfa_switch_state(page)
            if switch_state:
                safe_call(self.log, "检测到 MFA/Authenticator 开关已经开启，跳过重复切换", context="enable_openai_authenticator_mfa.self.log")
                return self._existing_mfa_result()
            if switch_state is False:
                safe_call(self.log, "检测到 MFA/Authenticator 开关当前关闭，开始开通", context="enable_openai_authenticator_mfa.self.log")
        except Exception as exc:
            ignore_best_effort_error(exc, "enable_openai_authenticator_mfa.self._mfa_switch_state", getattr(self, "log", None))
        entry = self._find_or_click_mfa_entry(page, 30)
        if entry == "already_enabled":
            return self._existing_mfa_result()
        if entry == "missing":
            safe_call(self.log, "ChatGPT Security 未显示 MFA 区块，切换 API Platform Profile Security 检查", context="enable_openai_authenticator_mfa.self.log")
            if self._open_platform_security(page):
                entry = self._find_or_click_mfa_entry(page, 20)
        if entry == "missing":
            summary = self._settings_controls_summary(page)
            raise RuntimeError(f"ChatGPT 与 API Platform 均未显示可用 MFA 入口；可见操作: {summary[:300]}")
        if entry != "clicked":
            return {"mfa_status": "unavailable", "mfa_enabled": False, "mfa_method": "", "totp_secret": ""}
        captured = self._install_totp_response_capture(page)
        time.sleep(0.4)
        # Password re-verification if requested
        try:
            pw_inputs = [i for i in page.locator('input[type="password"]').all()]
        except Exception:
            pw_inputs = []
        if pw_inputs:
            if not current_password:
                return {"mfa_status": "requires_password", "mfa_enabled": False, "mfa_method": "", "totp_secret": ""}
            if not self._fill_password_locator(pw_inputs[0], str(current_password)):
                raise RuntimeError("MFA 开通前的密码复验填写失败")
            if not self._submit_mfa_code_form(page, pw_inputs) and not self._click_visible_text_any(page, continue_texts):
                raise RuntimeError("MFA 开通前的密码复验没有提交按钮")
        # Email identity gate if shown
        body0 = ""
        try:
            body0 = self._security_page_text(page)
        except Exception:
            body0 = ""
        url0 = ""
        try:
            url0 = str(page.url or "")
        except Exception as exc:
            ignore_best_effort_error(exc, "enable_openai_authenticator_mfa.str", getattr(self, "log", None))
        if self._looks_like_security_email_verification(body0, url0):
            self._advance_mfa_identity_gate(page)
            if not self._handle_security_email_verification_if_visible(page, time.time(), purpose="MFA 开通身份复验"):
                if "email-verification" in url0:
                    raise RuntimeError("email-verification")
        # Choose authenticator method
        if self._click_settings_row_action(page, row_markers, action_markers, True):
            time.sleep(0.4)
        self._click_visible_text_any(page, action_texts)
        self._click_visible_text_any(page, continue_texts)
        time.sleep(0.4)
        # Try to grab manual setup key first
        if self._click_visible_text_any(page, manual_key_texts):
            time.sleep(0.5)
        secret = self._totp_secret_from_page(page)
        if not secret and captured:
            for raw in captured:
                if raw.startswith("otpauth://"):
                    try:
                        qs = urlparse(raw).query
                        secret = (parse_qs(qs).get("secret") or [""])[0] or secret
                    except Exception as exc:
                        ignore_best_effort_error(exc, "enable_openai_authenticator_mfa.urlparse", getattr(self, "log", None))
                elif not secret:
                    secret = str(raw)
        if not secret:
            secret = self._totp_secret_from_qr_screenshot(page)
        secret = normalize_totp_secret(secret or "")
        if not secret:
            raise RuntimeError("MFA 设置页未取得验证器密钥（响应、手动密钥和二维码均未命中）")
        # Click next after QR
        self._click_visible_text_any(page, next_after_qr_texts)
        time.sleep(0.6)
        # Submit TOTP code
        deadline = time.time() + 30
        submitted = False
        while time.time() < deadline and not submitted:
            code_inputs = self._mfa_code_inputs(page)
            if code_inputs:
                safe_call(self.log, "已从 MFA 设置密钥步骤进入验证码确认步骤", context="enable_openai_authenticator_mfa.self.log")
                code, _ = _rw().generate_totp(secret)
                try:
                    self._force_fill_locator(code_inputs[0], str(code))
                except Exception:
                    try:
                        code_inputs[0].fill(str(code), timeout=3000)
                    except Exception as exc:
                        ignore_best_effort_error(exc, "enable_openai_authenticator_mfa.fill", getattr(self, "log", None))
                if not self._submit_mfa_code_form(page, code_inputs):
                    self._click_visible_text_any(page, done_texts)
                submitted = True
                break
            time.sleep(1)
        if not submitted:
            raise RuntimeError("已取得 MFA 密钥，但页面没有进入验证码输入步骤")
        time.sleep(2)
        # Confirm enabled
        try:
            state = self._mfa_switch_state(page)
            if state:
                return {
                    "mfa_status": "enabled",
                    "mfa_enabled": True,
                    "mfa_method": "authenticator",
                    "totp_secret": secret,
                }
        except Exception as exc:
            ignore_best_effort_error(exc, "enable_openai_authenticator_mfa.self._mfa_switch_state", getattr(self, "log", None))
        body2 = ""
        try:
            body2 = self._security_page_text(page)
        except Exception:
            body2 = ""
        if self._page_indicates_mfa_enabled(body2):
            return {
                "mfa_status": "enabled",
                "mfa_enabled": True,
                "mfa_method": "authenticator",
                "totp_secret": secret,
            }
        raise RuntimeError("MFA 验证码提交后未确认成功，请查看有头浏览器中的页面提示")

