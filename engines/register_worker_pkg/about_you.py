"""/about-you 资料页识别、分段日期/年龄填写与 create_account 提交诊断。"""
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
)


class AboutYouMixin:

    def _has_about_you_form(self, page):
        """判定当前页是不是 about-you（填写姓名/生日）表单。

        原版语义：先匹配多语言文案，文案不命中直接 False（不做输入框检查），
        命中后再要求至少 2 个可见的文本类输入控件，避免把登录页的单个邮箱框误判成 about-you。
        """
        try:
            text = page.locator("body").inner_text(timeout=1000).lower()
        except Exception:
            return True  # 读取失败时保守认为可能是（由调用方后续流程决定）
        has_about_text = (
            "tell us about you" in text
            or "about you" in text
            or "birth" in text
            or "how old are you" in text
            or "full name" in text
            or "finish creating account" in text
            or "confirmemos tu edad" in text
            or "fecha de nacimiento" in text
            or "nombre y apellidos" in text
            or "finalizar la creación de la cuenta" in text
            or "finalizar la creacion de la cuenta" in text
            or "氏名" in text
            or "何才" in text
            or "何歳" in text
            or "生年月日" in text
            or "年月日" in text
            or "生まれた年" in text
            or "生年" in text
            or "年齢" in text
            or "アカウントの作成を完了する" in text
            or "出生年" in text
            or "出生日期" in text
            or "年龄" in text
        )
        if not has_about_text:
            return False
        try:
            return len(
                self._visible_inputs(page, ["input", "textarea", "select", '[contenteditable="true"]'])
            ) >= 2
        except Exception:
            return False

    def _fill_about_you(self, page):
        profile = getattr(self, "_registration_profile", None)
        if not profile:
            profile = _rw().random_profile()
            self._registration_profile = profile
        name, birthdate = profile
        birth_year = str(birthdate).split("-")[0]
        age = max(18, datetime.now(timezone.utc).year - int(birth_year))
        self.log(
            f"填写基础资料: {name} / birthdate={birthdate} / birth_year={birth_year} / age={age}"
        )
        self._wait_for_about_you_inputs(page)
        self._fill_about_you_inputs(page, name, birthdate, birth_year, age)
        if not self._about_you_current_values_ok(page):
            self.log("基础资料填写校验未通过，清空重填一次")
            time.sleep(0.5)
            self._fill_about_you_inputs(page, name, birthdate, birth_year, age)
            if not self._about_you_current_values_ok(page):
                try:
                    values = self._about_you_form_values(page)
                except Exception:
                    values = "读取失败"
                self.log(f"基础资料二次填写后仍未通过校验，当前输入值={values}。本次不提交，等待外层重新填写")
                return
        self.log("基础资料已填写，等待 0.5 秒后提交")
        time.sleep(0.5)
        if not self._submit_about_you(page):
            reason = str(getattr(self, "_last_about_you_submit_reason", "") or "")
            diag = str(getattr(self, "_last_about_you_submit_diagnostic", "") or "").strip()
            if reason == "button_not_found":
                raise RuntimeError("基础资料已填写，但未找到“完成帐户创建”按钮")
            if diag:
                raise RuntimeError(f"基础资料提交失败: {diag}")
            raise RuntimeError("基础资料已填写，但提交未完成（未获取到具体接口诊断）")

    def _about_you_submit_done(self, page):
        url = ""
        try:
            url = str(page.url or "")
        except Exception:
            pass
        if "about-you" not in url:
            return True
        try:
            if self._should_probe_session(page) and self._has_chatgpt_session(page):
                return True
        except Exception:
            pass
        return False

    def _about_you_visible_error_text(self, page):
        try:
            body = page.locator("body").inner_text(timeout=1000) or ""
        except Exception:
            return ""
        error_hints = (
            "invalid", "error", "please", "must", "required",
            "无效", "錯誤", "错误", "必須", "必填",
            "エラー", "無効", "問題が発生", "やり直して", "作成できません",
        )
        for line in body.splitlines():
            line = line.strip()
            if not line:
                continue
            if any(h.lower() in line.lower() for h in error_hints):
                return _redact_auth_diagnostic_text(line, limit=200)
        return ""

    def _about_you_form_state(self, page):
        try:
            values = self._about_you_form_values(page)
        except Exception:
            values = {}
        try:
            values_ok = bool(self._about_you_current_values_ok(page))
        except Exception:
            values_ok = False
        return {
            "url": str(getattr(page, "url", "") or ""),
            "values": values,
            "values_ok": values_ok,
            "error": self._about_you_visible_error_text(page),
            "done": self._about_you_submit_done(page),
        }

    def _capture_about_you_submit_state(self, page):
        try:
            state = self._about_you_form_state(page)
            self._last_about_you_submit_diagnostic = json.dumps(state, ensure_ascii=False)[:500]
            return state
        except Exception as exc:
            self._last_about_you_submit_diagnostic = f"capture failed: {exc}"
            return {}

    def _resync_about_you_react_fields(self, page):
        try:
            page.evaluate(
                '() => {'
                ' document.querySelectorAll(\'input\').forEach(el => {'
                ' el.dispatchEvent(new Event(\'input\', { bubbles: true }));'
                ' el.dispatchEvent(new Event(\'change\', { bubbles: true }));'
                ' el.dispatchEvent(new Event(\'blur\', { bubbles: true }));'
                ' });'
                '}'
            )
            return True
        except Exception:
            return False

    def _about_you_submit_lock(self):
        email = str(getattr(self.account, "email", "") or "").lower()
        with ABOUT_YOU_SUBMIT_LOCKS_GUARD:
            lock = ABOUT_YOU_SUBMIT_LOCKS.get(email)
            if lock is None:
                lock = threading.RLock()
                ABOUT_YOU_SUBMIT_LOCKS[email] = lock
        return lock

    def _submit_about_you(self, page):
        lock = self._about_you_submit_lock()
        with lock:
            return self._submit_about_you_once(page)

    def _reload_about_you_for_fresh_token(self, page):
        try:
            page.reload(wait_until="domcontentloaded", timeout=60000)
            return True
        except Exception:
            return False

    def _submit_about_you_once(self, page):
        self._last_about_you_submit_reason = ""
        self._last_about_you_create_account_status = None
        if not self._has_about_you_form(page):
            return True
        self._capture_about_you_submit_state(page)
        if not self._about_you_current_values_ok(page):
            self._fill_about_you(page)
            self._resync_about_you_react_fields(page)
        self._focus_about_you_submit_or_body(page)
        with _AuthEndpointObserver(page, "/api/accounts/create_account") as create_observer:
            if not self._click_finish_creating_account(page):
                if not self._click_continue(page):
                    self._last_about_you_submit_reason = "button_not_found"
                    self._last_about_you_submit_diagnostic = "未找到“完成帐户创建”按钮"
                    return False
            submit_started = time.time()
            submit_deadline = submit_started + 25.0
            extended_for_create_200 = False
            failure_observed_at = 0.0
            while time.time() < submit_deadline:
                self._ensure_flow_alive(page)
                if self._about_you_submit_done(page):
                    return True
                if create_observer.has_success and not extended_for_create_200:
                    extended_for_create_200 = True
                    submit_deadline = max(submit_deadline, time.time() + 45.0)
                    try:
                        self.log("[认证] create_account 已返回 HTTP 200，延长回调跳转等待至 60s")
                    except Exception:
                        pass
                if (
                    create_observer.statuses
                    and not create_observer.has_success
                    and not create_observer.inflight
                ):
                    if not failure_observed_at:
                        failure_observed_at = time.time()
                    elif time.time() - failure_observed_at >= 0.5:
                        err = self._about_you_visible_error_text(page)
                        diag = f"create_account 返回 {create_observer.summary()}"
                        if err:
                            diag = f"{diag}；页面提示: {err}"
                        self._last_about_you_submit_reason = "create_account_failed"
                        self._last_about_you_create_account_status = create_observer.last_status
                        self._last_about_you_submit_diagnostic = diag
                        try:
                            self.log(f"[认证] 基础资料提交接口失败: {diag}")
                        except Exception:
                            pass
                        return False
                err = self._about_you_visible_error_text(page)
                if err and not create_observer.has_success:
                    if create_observer.started:
                        diag = f"create_account {create_observer.summary()}；页面提示: {err}"
                    else:
                        diag = f"页面提示: {err}"
                    self._last_about_you_submit_reason = "page_error"
                    self._last_about_you_create_account_status = create_observer.last_status
                    self._last_about_you_submit_diagnostic = diag
                    try:
                        self.log(f"[认证] 基础资料页提示错误: {diag}")
                    except Exception:
                        pass
                    return False
                try:
                    page.wait_for_timeout(500)
                except Exception:
                    time.sleep(0.5)
            waited_s = max(25, int(round(time.time() - submit_started)))
            self._last_about_you_submit_reason = "timeout"
            self._last_about_you_create_account_status = create_observer.last_status
            if create_observer.started:
                diag = f"提交后 {waited_s}s 页面无跳转（create_account: {create_observer.summary()}）"
            else:
                diag = f"点击提交后 {waited_s}s 页面无跳转且未观察到 create_account 请求"
            self._last_about_you_submit_diagnostic = diag
            try:
                self.log(f"[认证] 基础资料提交超时: {diag}")
            except Exception:
                pass
            return False

    def _click_finish_creating_account(self, page):
        texts = (
            'Finish creating account', '完成帐户创建', '完成账户创建',
            'アカウントの作成を完了する', '作成を完了', 'Finalizar la creación de la cuenta',
            'Terminer la création du compte', 'Créer un compte', 'Accepter', 'Continuer',
            'Kontoerstellung abschließen', 'Weiter', 'Account aanmaken voltooien',
            'Completa la creazione dell’account', 'Agree', 'Continue',
        )
        if self._click_button_by_text(page, texts):
            return True
        try:
            btn = page.locator('button[type="submit"]:visible').first
            if btn.is_visible(timeout=1000):
                btn.click(timeout=5000)
                return True
        except Exception:
            pass
        return False

    def _wait_for_about_you_inputs(self, page, timeout=10):
        deadline = time.time() + float(timeout)
        while time.time() < deadline:
            try:
                values = self._about_you_form_values(page)
                if values:
                    return True
            except Exception:
                pass
            time.sleep(0.5)
        return False

    def _fill_about_you_inputs(self, page, name, birthdate, birth_year, age):
        second_context = self._about_you_second_field_context(page)
        second_kind = self._about_you_second_field_kind_from_context(second_context)
        second_value = self._about_you_second_field_value(second_kind, birth_year, age, birthdate, second_context)
        self.log(f"基础资料字段识别: second_kind={second_kind} / second_value={second_value}")
        if second_kind == "birth_date":
            values = self._fill_about_you_birth_date_components_if_present(page, name, birthdate, second_context)
            if values:
                time.sleep(0.2)
                self._fill_visible_input_by_keyboard(page, 0, name)
                time.sleep(0.15)
                current_values = self._about_you_form_values(page)
                if self._about_you_values_ok(current_values, second_kind):
                    self._focus_about_you_submit_or_body(page)
                    self.log("基础资料已按年月日分栏填写，并确认姓名在当前表单中保留")
                    return
            # 若页面未匹配分段日期控件，优先尝试切到更稳定的年龄输入模式
            if self._switch_about_you_to_age_mode(page):
                time.sleep(0.3)
                new_ctx = self._about_you_second_field_context(page)
                if self._about_you_second_field_kind_from_context(new_ctx) == "age":
                    second_kind = "age"
                    second_value = str(age)
                    self.log(f"基础资料已切换为年龄模式: second_value={second_value}")
        self._fill_visible_input_by_keyboard(page, 0, name)
        try:
            self._fill_visible_input_by_keyboard(page, 1, second_value)
        except RuntimeError as exc:
            if second_kind == "birth_date" and "填写后值不符" in str(exc):
                # 兼容分栏日期控件（如 React Aria 年份框被限制为 4 位）触发的值不符：改走分栏或切换年龄
                values = self._fill_about_you_birth_date_components_if_present(page, name, birthdate, second_context)
                if values and self._about_you_values_ok(self._about_you_form_values(page), second_kind):
                    self._focus_about_you_submit_or_body(page)
                    self.log("基础资料已回退至年月日分栏填写")
                    return
                if self._switch_about_you_to_age_mode(page):
                    time.sleep(0.3)
                    self._fill_visible_input_by_keyboard(page, 0, name)
                    self._fill_visible_input_by_keyboard(page, 1, str(age))
                    self._focus_about_you_submit_or_body(page)
                    self.log(f"基础资料已回退切换年龄模式填写: age={age}")
                    return
            raise
        self._focus_about_you_submit_or_body(page)
        values = self._about_you_form_values(page)
        if self._about_you_values_ok(values, second_kind):
            self.log("基础资料已通过键盘输入")
            return
        self._fill_about_you_inputs_by_dom(page, name, second_value)
        try:
            self.log(f"基础资料 DOM 兜底填写完成: {self._about_you_form_values(page)}")
        except Exception:
            pass

    def _switch_about_you_to_age_mode(self, page):
        texts = (
            'Use age instead', 'Use your age', 'Use age',
            '输入年龄', '使用年龄',
            '年齢を入力', '年齢を使用する', '年齢で入力',
        )
        return self._click_visible_text_any(page, texts)

    def _fill_about_you_inputs_by_dom(self, page, name, second_value, second_kind=""):
        name = str(name or "").strip()
        second_value = str(second_value or "").strip()
        try:
            inputs = page.locator("input:visible")
            cnt = inputs.count()
        except Exception:
            return False
        if cnt == 0:
            return False
        try:
            if cnt >= 1 and name:
                self._force_fill_locator(inputs.nth(0), name)
            if cnt >= 2 and second_value:
                self._force_fill_locator(inputs.nth(1), second_value)
        except Exception:
            return False
        return True

    def _visible_input_values(self, page):
        selectors = ('input',)
        out = []
        targets = self._visible_inputs(page, selectors)
        for t in targets:
            try:
                v = t.evaluate("(el) => el.value || ''")
            except Exception:
                v = ""
            out.append(str(v or ""))
        return out

    def _about_you_date_segment_values(self, page):
        """读取 React Aria 等 contenteditable/spinbutton 分段日期控件中的 [年, 月, 日] 数值。"""
        js = """() => {
            const visible = (el) => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
            };
            const pick = (sels) => {
                for (const sel of sels) {
                    for (const el of document.querySelectorAll(sel)) {
                        if (visible(el)) return (el.isContentEditable ? (el.textContent || '') : (el.value || '')).trim();
                    }
                }
                return '';
            };
            const y = pick(['[data-type="year"]', '[role="spinbutton"][aria-label*="year" i]', '[role="spinbutton"][aria-label*="年"]']);
            const m = pick(['[data-type="month"]', '[role="spinbutton"][aria-label*="month" i]', '[role="spinbutton"][aria-label*="月"]']);
            const d = pick(['[data-type="day"]', '[role="spinbutton"][aria-label*="day" i]', '[role="spinbutton"][aria-label*="日"]']);
            if (y || m || d) return [y, m, d];
            return [];
        }"""
        try:
            segs = page.evaluate(js)
        except Exception:
            return []
        if isinstance(segs, list) and len(segs) == 3 and any(str(s or "").strip() for s in segs):
            return [re.sub(r"\D", "", str(s or "")) for s in segs]
        return []

    def _about_you_form_values(self, page):
        try:
            vals = self._visible_input_values(page)
        except Exception:
            vals = []
        if len(vals) < 4:
            segs = self._about_you_date_segment_values(page)
            if len(segs) == 3 and all(segs):
                # 仅保留姓名 input + [年, 月, 日]，供 _about_you_values_ok 校验
                head = vals[:1] if vals else [""]
                return head + segs
        return vals

    def _about_you_values_ok(self, values, second_kind):
        """校验 about-you 表单值是否合法。values[0]=姓名，values[1] 是 second_kind 对应的值；
        birth_date 还允许 values[1:4] = [Y, M, D] 或 [D, M, Y]。"""
        if not values:
            return False
        first = str(values[0] or "").strip()
        if not first:
            return False
        if second_kind == "age":
            if len(values) < 2:
                return False
            try:
                age = int(str(values[1] or "").strip())
            except Exception:
                return False
            return 13 <= age <= 120
        if second_kind == "birth_year":
            if len(values) < 2:
                return False
            year_str = str(values[1] or "").strip()
            if not re.fullmatch(r"\d{4}", year_str):
                return False
            year = int(year_str)
            return 1900 <= year <= datetime.now(timezone.utc).year
        if second_kind == "birth_date":
            rest = [str(v or "").strip() for v in values[1:]]
            if len(rest) == 1:
                return bool(self._parse_about_you_birth_date(rest[0]))
            if len(rest) >= 3:
                # 三种顺序都接受
                a, b, c = rest[0], rest[1], rest[2]
                if re.fullmatch(r"\d{4}", a):
                    iso = f"{a}-{b}-{c}"
                else:
                    iso = f"{c}-{b}-{a}"
                return bool(self._parse_about_you_birth_date(iso))
            return False
        return False

    def _about_you_birth_date_from_values(self, values):
        for v in values:
            bd = self._parse_about_you_birth_date(v)
            if bd:
                return bd
        return ""

    def _parse_about_you_birth_date(self, value):
        text = str(value or "").strip()
        if not text:
            return ""
        m = re.match(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text)
        if m:
            return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        m = re.match(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", text)
        if m:
            return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
        return ""

    def _about_you_current_values_ok(self, page):
        try:
            values = self._about_you_form_values(page)
            second_kind = self._about_you_second_field_kind(page)
            return bool(self._about_you_values_ok(values, second_kind))
        except Exception:
            return False

    def _about_you_second_field_selectors(self, page):
        return (
            'input[name="birthdate"]', 'input[name="birth_date"]',
            'input[name*="birth" i]', 'input[placeholder*="birth" i]',
            'input[placeholder*="YYYY" i]', 'input[placeholder*="年" i]',
            'input[type="date"]', 'input[name="age"]', 'input[name*="age" i]',
        )

    def _about_you_second_field_value(self, second_kind, birth_year="", age="", birthdate="", context=""):
        """双签名：原版 (second_kind, birth_year, age, birthdate, context) 返回要填的字符串；
        简化版 (page) 抓 DOM 值。"""
        if second_kind in ("birth_year", "birth_date", "age"):
            birth_year = str(birth_year or "")
            age = str(age or "")
            birthdate = str(birthdate or "")
            context = str(context or "")
            if second_kind == "age":
                return age
            if second_kind == "birth_year":
                return birth_year
            return self._format_about_you_birth_date(birthdate or f"{birth_year}-01-01", context)
        # 简化版（DOM 抓值）
        page = second_kind
        for sel in self._about_you_second_field_selectors(page):
            try:
                v = self._visible_input_value_by_selector(page, sel)
                if v:
                    return v
            except Exception:
                continue
        return ""

    def _format_about_you_birth_date(self, birth, context):
        """根据 context（页面提示/placeholder）把 ISO birthdate 格式化成当地期望形式。"""
        bd = self._parse_about_you_birth_date(birth)
        if not bd:
            return str(birth or "")
        year_s, month_s, day_s = self._about_you_birth_date_parts(bd)
        ctx = re.sub(r"\s+", " ", str(context or "").strip()).lower()
        if "type=date" in ctx:
            return bd
        if re.search(r"生年月日|年月日", ctx):
            return f"{year_s}/{month_s}/{day_s}"
        if re.search(r"\btt\s*\.\s*mm\s*\.\s*jjjj\b", ctx):
            return f"{day_s}.{month_s}.{year_s}"
        if "geburtstag" in ctx or "geburtsdatum" in ctx:
            return f"{day_s}.{month_s}.{year_s}"
        if re.search(r"tt\s*\.\s*mm\b|dd\s*[./-]\s*mm\b|日\s*[/.\-]\s*月", ctx):
            return f"{day_s}/{month_s}/{year_s}"
        if re.search(r"mm\s*/\s*dd\s*/\s*yyyy", ctx):
            return f"{month_s}/{day_s}/{year_s}"
        if re.search(r"dd\s*/\s*mm\s*/\s*yyyy", ctx):
            return f"{day_s}/{month_s}/{year_s}"
        if re.search(r"dd\s*/\s*mm\s*/\s*aaaa|fecha\s+de\s+nacimiento", ctx):
            return f"{day_s}/{month_s}/{year_s}"
        return bd

    def _about_you_birth_date_parts(self, birthdate):
        """把 ISO birthdate 拆成 (year, month, day)，全部 zero-padded 字符串。"""
        bd = self._parse_about_you_birth_date(birthdate)
        if not bd:
            raise ValueError("无法解析出生日期")
        year, month, day = bd.split("-", 2)
        return f"{int(year):04d}", f"{int(month):02d}", f"{int(day):02d}"

    def _fill_date_segment_element(self, page, selectors, digits: str) -> bool:
        """点击并键盘键入 React Aria spinbutton / contenteditable 日期分段（仅输入纯数字，避免 4 位年份溢出成 2021）。"""
        js_find = """({selectors}) => {
            for (const sel of selectors) {
                for (const el of document.querySelectorAll(sel)) {
                    const r = el.getBoundingClientRect();
                    const s = getComputedStyle(el);
                    if (r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none') {
                        el.scrollIntoView({ block: 'center', inline: 'center' });
                        const r2 = el.getBoundingClientRect();
                        el.focus();
                        return { x: r2.left + r2.width / 2, y: r2.top + r2.height / 2, sel };
                    }
                }
            }
            return null;
        }"""
        try:
            hit = page.evaluate(js_find, {"selectors": list(selectors)})
        except Exception:
            hit = None
        if not isinstance(hit, dict):
            return False
        try:
            page.mouse.click(float(hit["x"]), float(hit["y"]))
        except Exception:
            pass
        try:
            page.keyboard.type(str(digits), delay=35)
        except Exception:
            return False
        time.sleep(0.1)
        return True

    def _fill_about_you_birth_date_components_if_present(self, page, name, birthdate, context=None):
        try:
            year, month, day = self._about_you_birth_date_parts(birthdate)
        except Exception:
            return []
        # 1) 优先处理 React Aria DateField 分段控件（data-type="year/month/day" 或 spinbutton 年/月/日）
        seg_y = ('[data-type="year"]', '[role="spinbutton"][aria-label*="year" i]', '[role="spinbutton"][aria-label*="年"]')
        seg_m = ('[data-type="month"]', '[role="spinbutton"][aria-label*="month" i]', '[role="spinbutton"][aria-label*="月"]')
        seg_d = ('[data-type="day"]', '[role="spinbutton"][aria-label*="day" i]', '[role="spinbutton"][aria-label*="日"]')
        if (
            self._fill_date_segment_element(page, seg_y, year)
            and self._fill_date_segment_element(page, seg_m, month)
            and self._fill_date_segment_element(page, seg_d, day)
        ):
            vals = self._about_you_form_values(page)
            if len(vals) >= 4:
                return vals
        # 2) 回退到传统三栏 <input>（兼容英文及日/中文 aria-label / placeholder）
        y_sel = (
            'input[name*="year" i]', 'input[placeholder*="YYYY" i]',
            'input[aria-label*="year" i]', 'input[aria-label*="年"]', 'input[placeholder*="年"]',
        )
        m_sel = (
            'input[name*="month" i]', 'input[placeholder*="MM" i]',
            'input[aria-label*="month" i]', 'input[aria-label*="月"]', 'input[placeholder*="月"]',
        )
        d_sel = (
            'input[name*="day" i]', 'input[placeholder*="DD" i]',
            'input[aria-label*="day" i]', 'input[aria-label*="日"]', 'input[placeholder*="日"]',
        )
        ok1 = self._fill_first_visible(page, y_sel, year)
        ok2 = self._fill_first_visible(page, m_sel, month)
        ok3 = self._fill_first_visible(page, d_sel, day)
        if ok1 and ok2 and ok3:
            return self._about_you_form_values(page)
        return []

    @staticmethod
    def _about_you_second_field_kind_from_context(context):
        """从页面提示文案判断 about-you 第二字段的种类：birth_date / birth_year / age。

        "使用 X"指令是切换链接（"现在用 X 填"的意思），与近邻问句（"X は？" / "X?"）优先级相反——
        必须先识别哪个是当前激活的字段，再看是否有切换链接指向另一种。
        """
        text = re.sub(r"\s+", " ", str(context or "").strip())
        lowered = text.lower()

        # 切换链接的"使用 X"指令：当文案里出现"X は? / X?" 是问句（当前字段），
        # 同一句话里后面的"Y を使用する/使用 Y"是给用户切换用的。
        # 例：「何才ですか？ 氏名 年齢 生年月日を使用する」= 当前是 age 模式，可切到 birth_date。
        has_switch_to_birth = bool(re.search(r"生年月日を使用する|年月日を使用する|生年月日で入力", text))
        has_switch_to_age = bool(re.search(r"年齢を使用する|年齢で入力", text))
        has_use_birth_en = bool(re.search(r"use\s+(your\s+)?(date\s+of\s+birth|birthdate|birth\s+date)", lowered, flags=re.I))
        has_use_age_en = bool(re.search(r"use\s+(your\s+)?age", lowered, flags=re.I))

        # 问句上下文（带 ?、 は、： 或直接以短词出现）
        age_question = bool(re.search(r"\bage\b\s*(\?|：|:|$)|how\s*old", lowered, flags=re.I))
        age_question = age_question or bool(re.search(r"年齢|年龄|年纪|何才|何歳", text))
        birth_question = bool(re.search(r"date\s*of\s*birth|birthdate|birthday|\bdob\b|fecha\s+de\s+nacimiento|\bnacimiento\b|\bgeburtstag\b|\bgeburtsdatum\b|生年月日|年月日|出生日期|\bdd\s*[/.-]\s*mm|\bmm\s*/\s*dd\b|\bdd\s*/\s*mm\b|\btt\s*\.\s*mm\b", lowered, flags=re.I))

        if has_switch_to_birth or has_use_birth_en:
            # 链接是"使用出生日期"——那当前就不是 birth_date；当前是什么看问句。
            if age_question:
                return "age"
            return "birth_year"
        if has_switch_to_age or has_use_age_en:
            # 链接是"使用年龄"——当前是出生日期模式
            return "birth_date"
        # 无切换指令：直接看问句/字段提示词的强度
        if birth_question:
            return "birth_date"
        if age_question:
            return "age"
        if re.search(r"生まれた年|生年|出生年|出生年份|birth\s*year|year\s*of\s*birth|born\s*year", lowered, flags=re.I):
            return "birth_year"
        return "birth_year"

    def _about_you_second_field_context(self, page):
        try:
            body = page.locator("body").inner_text(timeout=1000) or ""
        except Exception:
            return ""
        return body[:600]

    def _about_you_second_field_kind(self, page):
        ctx = self._about_you_second_field_context(page)
        return self._about_you_second_field_kind_from_context(ctx)

    def _focus_about_you_submit_or_body(self, page):
        try:
            page.evaluate(
                '() => {'
                ' const submit = document.querySelector(\'button[type="submit"]\') || document.querySelector(\'form button\');'
                ' if (submit) submit.focus(); else document.body.focus();'
                '}'
            )
            return True
        except Exception:
            return False
