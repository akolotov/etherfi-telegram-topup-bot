from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Protocol

from etherfi_bot.domain import BotConfig, SafeTxStatus, UserConfig, UserState


class Clock(Protocol):
    def now(self) -> datetime:
        """Return the current timezone-aware UTC datetime."""


class TelegramGateway(Protocol):
    async def send_low_balance_prompt(self, user: UserConfig, balance: Decimal) -> int:
        """Send a low-balance message with Top Up and ignore buttons."""

    async def send_safe_tx_created(self, user: UserConfig, safe_tx_id: str) -> int:
        """Notify the user that a Safe transaction exists and needs signatures."""

    async def send_top_up_not_needed(self, user: UserConfig) -> int:
        """Notify the user that the latest balance no longer needs a top-up."""

    async def send_insufficient_safe_balance(self, user: UserConfig) -> int:
        """Notify the user that the Safe cannot fund the requested top-up."""

    async def send_safe_tx_pending_prompt(self, user: UserConfig, safe_tx_id: str) -> int:
        """Send a pending Safe transaction reminder without inline buttons."""

    async def send_existing_safe_tx_notice(self, user: UserConfig, safe_tx_id: str) -> int:
        """Remind the user about an already pending Safe transaction."""

    async def remove_buttons(self, telegram_user_id: int, message_id: int) -> None:
        """Remove inline buttons from a previously sent message."""

    async def send_admin_error(self, admin_telegram_user_id: int, message: str) -> None:
        """Send an operational error to the configured admin account."""

    async def can_reach_private_chat(self, telegram_user_id: int) -> bool:
        """Return whether Telegram currently exposes this private chat to the bot."""

    async def configure_top_up_menu(self, user: UserConfig) -> None:
        """Configure the private-chat menu button for manual top-up."""

    async def reset_top_up_menu(self, user: UserConfig) -> None:
        """Restore the private-chat menu button to the bot default."""

    async def send_manual_top_up_launcher(self, user: UserConfig) -> int:
        """Send a fallback button that opens the manual top-up Mini App."""

    async def send_manual_top_up_confirmation(
        self,
        user: UserConfig,
        *,
        request_id: str,
        amount: Decimal,
        safe_balance: Decimal,
    ) -> int:
        """Send a one-time manual top-up confirmation."""


class BalanceProvider(Protocol):
    async def get_balance(self, account_address: str, token_address: str) -> Decimal:
        """Read the configured token balance for the target account in Optimism."""


class SafeBalanceProvider(Protocol):
    async def get_available_balance(self, user: UserConfig) -> Decimal:
        """Read the Safe's available Arbitrum Aave native-USDC position."""


class SafeWalletClient(Protocol):
    async def create_top_up_tx(
        self,
        user: UserConfig,
        amount: Decimal,
        safe_proposer_private_key: str,
    ) -> str:
        """Create or register a Safe transaction in Arbitrum."""

    async def get_tx_status(self, user: UserConfig, safe_tx_id: str) -> SafeTxStatus:
        """Return whether the Safe transaction is pending or final."""


class PrivateKeyProvider(Protocol):
    async def read_private_key(self, file_path: str) -> str:
        """Read a Safe proposer private key from a configured file path."""


class ConfigRepository(Protocol):
    def load(self) -> BotConfig:
        """Load bot configuration."""


class StateRepository(Protocol):
    def load(self, telegram_user_id: int) -> UserState:
        """Load state for one Telegram user or return a default S0 state."""

    def save(self, state: UserState) -> None:
        """Persist one user's FSM state."""

    def list_states(self) -> list[UserState]:
        """Load all persisted states."""
