"""HeroSMS phone pool adapter (:class:`HeroSmsPhoneProvider`)."""
from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from adapters.hero_sms_client import HeroSmsClient
from adapters.hero_sms_infra import (
    HERO_SMS_OPENAI_SERVICE,
    Activation,
    ActivationStatus,
    HeroSmsConfig,
    HeroSmsLowBalanceError,
    PriceQuote,
)


class HeroSmsPhoneProvider:
    """
    HeroSMS 手机号提供者
    集成到现有的手机号池系统
    """

    def __init__(
        self,
        config: HeroSmsConfig,
        log_func: Callable[[str], None] = None,
        *,
        client: Any = None,
        client_factory: Callable[..., Any] | None = None,
    ):
        if client is not None:
            self.client = client
        elif callable(client_factory):
            self.client = client_factory(config, log_func)
        else:
            self.client = HeroSmsClient(config, log_func)
        self.config = config
        self.log = log_func or print
        self.current_activation: Optional[Activation] = None

    def get_phone_number(
        self,
        service: str = HERO_SMS_OPENAI_SERVICE,
        country: int | None = None,
        excluded_countries: set[int] | None = None,
    ) -> Optional[str]:
        """获取手机号"""
        if self.config.min_balance and self.config.min_balance > 0:
            bal = self.client.get_balance(force_refresh=True)
            if bal < self.config.min_balance:
                msg = (
                    f"HeroSMS 余额保护触发：当前余额 ${bal:.2f} 低于预警下限 "
                    f"${self.config.min_balance:.2f}，已自动中止拿号"
                )
                self.log(msg)
                raise HeroSmsLowBalanceError(msg)

        prev_act = self.current_activation
        if prev_act is not None and prev_act.status in {
            ActivationStatus.WAIT_CODE,
            ActivationStatus.WAIT_RETRY,
            ActivationStatus.WAIT_RESEND,
        }:
            try:
                self.client.cancel_activation(prev_act.activation_id, created_at=prev_act.created_at)
            except Exception:
                pass
            self.current_activation = None

        eff_country = country if country is not None else self.config.default_country
        use_lowest = bool(self.config.auto_lowest_price) or (
            bool(self.config.prefer_country_lowest_tier) and int(eff_country or 0) > 0
        )
        if use_lowest:
            activation = self.client.get_number_at_lowest_price(
                service=service,
                country=country,
                excluded_countries=excluded_countries,
            )
        else:
            activation = self.client.get_number_v2(service=service, country=country)
        if activation:
            self.current_activation = activation
            return activation.phone_number
        return None

    def get_verification_code(
        self,
        timeout: int = 180,
        *,
        stop_event: threading.Event | None = None,
    ) -> Optional[str]:
        """获取验证码"""
        if not self.current_activation:
            self.log("没有活动的激活")
            return None

        try:
            return self.client.wait_for_code(
                self.current_activation.activation_id,
                timeout=timeout,
                stop_event=stop_event,
            )
        except TypeError:
            return self.client.wait_for_code(
                self.current_activation.activation_id,
                timeout=timeout,
            )

    def finish(self) -> bool:
        """完成激活"""
        if self.current_activation:
            act_id = self.current_activation.activation_id
            if self.client.finish_activation(act_id):
                self.current_activation = None
                return True
            return False
        return False

    def cancel(self) -> bool:
        """取消激活（遇 409 / 125s 保护窗口自动进入延迟退单队列）"""
        if self.current_activation:
            act = self.current_activation
            if self.client.cancel_activation(act.activation_id, created_at=act.created_at):
                self.current_activation = None
                return True
            return False
        return False

    def get_balance(self, *, force_refresh: bool = False) -> float:
        """获取余额"""
        return self.client.get_balance(force_refresh=force_refresh)

    def get_countries(self, *, force_refresh: bool = False) -> dict[int, dict[str, Any]]:
        """获取支持的国家列表"""
        return self.client.get_countries(force_refresh=force_refresh)

    def get_country_quotes_summary(
        self,
        service: str = HERO_SMS_OPENAI_SERVICE,
        max_price: float = 0.0,
        include_out_of_stock: bool = True,
        *,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """获取国家实时价格与库存汇总"""
        return self.client.get_country_quotes_summary(
            service=service,
            max_price=max_price,
            include_out_of_stock=include_out_of_stock,
            force_refresh=force_refresh,
        )

    def get_lowest_price(
        self,
        service: str = HERO_SMS_OPENAI_SERVICE,
        country: int = 0,
        *,
        force_refresh: bool = False,
    ) -> Optional[PriceQuote]:
        """查询当前服务的最低有库存报价。"""
        return self.client.get_lowest_price(service=service, country=country, force_refresh=force_refresh)
