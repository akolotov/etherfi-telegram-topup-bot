from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from etherfi_bot.domain import (
    BotState,
    ManualTopUpConfig,
    ManualTopUpError,
    TelegramForbiddenError,
    UserState,
)
from tests.conftest import make_dispatcher, make_user


def configured_user():
    return make_user(
        manual_top_up=ManualTopUpConfig(
            preset_amounts=(Decimal("250"), Decimal("500"), Decimal("1000")),
            max_custom_amount=Decimal("5000"),
        )
    )


def test_context_reads_fresh_target_and_safe_balances(harness_factory) -> None:
    harness = harness_factory(configured_user())
    harness.fsm.start(harness.user)
    harness.balances.set_balance(harness.user.target_account, "312.45")
    harness.safe_balances.set_balance(harness.user.safe_account, "4200.25")

    context = harness.fsm.manual_top_up_context(harness.user)

    assert context.target_balance == Decimal("312.45")
    assert context.safe_balance == Decimal("4200.25")
    assert context.maximum_amount == Decimal("4200.25")
    assert context.preset_amounts == (Decimal("250"), Decimal("500"), Decimal("1000"))


def test_custom_amount_is_confirmed_in_chat_then_created_exactly(harness_factory) -> None:
    harness = harness_factory(configured_user())
    harness.fsm.start(harness.user)
    harness.balances.set_balance(harness.user.target_account, "15")
    harness.safe_balances.set_balance(harness.user.safe_account, "4000")

    prepared = harness.fsm.prepare_manual_top_up(harness.user, Decimal("1250.50"))
    assert prepared.state is BotState.MONITORING
    assert prepared.manual_top_up_message_id is not None
    assert harness.safe.created_txs == []

    confirmed = harness.fsm.callback_manual_top_up_confirm(
        harness.user,
        prepared.manual_top_up_message_id,
        prepared.manual_top_up_request_id,
    )

    assert confirmed.state is BotState.MONITORING
    assert confirmed.pending_safe_tx_id is None
    assert harness.safe.created_txs[0].amount == Decimal("1250.50")
    assert confirmed.manual_top_up_request_id is None

    ticked = harness.fsm.balance_tick(harness.user)

    assert ticked.state is BotState.MONITORING
    assert ticked.pending_safe_tx_id is None


def test_repeated_manual_top_up_creates_another_safe_proposal(harness_factory) -> None:
    harness = harness_factory(configured_user())
    harness.fsm.start(harness.user)
    harness.safe_balances.set_balance(harness.user.safe_account, "4000")

    first = harness.fsm.prepare_manual_top_up(harness.user, Decimal("500"))
    harness.fsm.callback_manual_top_up_confirm(
        harness.user,
        first.manual_top_up_message_id,
        first.manual_top_up_request_id,
    )
    second = harness.fsm.prepare_manual_top_up(harness.user, Decimal("750"))
    state = harness.fsm.callback_manual_top_up_confirm(
        harness.user,
        second.manual_top_up_message_id,
        second.manual_top_up_request_id,
    )

    assert state.state is BotState.MONITORING
    assert state.pending_safe_tx_id is None
    assert [tx.amount for tx in harness.safe.created_txs] == [
        Decimal("500"),
        Decimal("750"),
    ]


def test_low_balance_after_manual_top_up_can_create_automatic_proposal(
    harness_factory,
) -> None:
    harness = harness_factory(configured_user())
    harness.fsm.start(harness.user)
    harness.balances.set_balance(harness.user.target_account, "15")
    harness.safe_balances.set_balance(harness.user.safe_account, "4000")
    prepared = harness.fsm.prepare_manual_top_up(harness.user, Decimal("500"))
    harness.fsm.callback_manual_top_up_confirm(
        harness.user,
        prepared.manual_top_up_message_id,
        prepared.manual_top_up_request_id,
    )

    harness.balances.set_balance(harness.user.target_account, "1")
    low_state = harness.fsm.balance_tick(harness.user)
    automatic_state = harness.fsm.callback_top_up(
        harness.user, low_state.current_message_id
    )

    assert automatic_state.state is BotState.SAFE_TX_PENDING
    assert automatic_state.pending_safe_tx_id is not None
    assert [tx.amount for tx in harness.safe.created_txs] == [
        Decimal("500"),
        Decimal("19"),
    ]


def test_balance_recovery_clears_snooze_during_manual_confirmation(
    harness_factory,
) -> None:
    harness = harness_factory(configured_user())
    harness.fsm.start(harness.user)
    harness.balances.set_balance(harness.user.target_account, "1")
    prompt = harness.fsm.balance_tick(harness.user)
    harness.fsm.callback_ignore_for_24h(harness.user, prompt.current_message_id)
    harness.safe_balances.set_balance(harness.user.safe_account, "1000")
    prepared = harness.fsm.prepare_manual_top_up(harness.user, Decimal("500"))

    harness.balances.set_balance(harness.user.target_account, "20")
    recovered = harness.fsm.balance_tick(harness.user)

    assert recovered.low_balance_snoozed_until is None

    harness.fsm.callback_manual_top_up_cancel(
        harness.user,
        prepared.manual_top_up_message_id,
        prepared.manual_top_up_request_id,
    )
    harness.balances.set_balance(harness.user.target_account, "1")
    low_again = harness.fsm.balance_tick(harness.user)

    assert low_again.state is BotState.LOW_PROMPT
    assert low_again.current_message_id is not None


def test_confirm_rereads_safe_balance_and_refuses_if_it_dropped(harness_factory) -> None:
    harness = harness_factory(configured_user())
    harness.fsm.start(harness.user)
    harness.safe_balances.set_balance(harness.user.safe_account, "1000")
    prepared = harness.fsm.prepare_manual_top_up(harness.user, Decimal("900"))
    harness.safe_balances.set_balance(harness.user.safe_account, "800")

    state = harness.fsm.callback_manual_top_up_confirm(
        harness.user,
        prepared.manual_top_up_message_id,
        prepared.manual_top_up_request_id,
    )

    assert state.state is BotState.MONITORING
    assert harness.safe.created_txs == []
    assert harness.telegram.messages[-1].kind == "insufficient_safe_balance"


def test_prepare_safe_balance_failure_preserves_low_prompt(harness_factory) -> None:
    harness = harness_factory(configured_user())
    harness.fsm.start(harness.user)
    harness.balances.set_balance(harness.user.target_account, "0")
    low_state = harness.fsm.balance_tick(harness.user)
    low_message_id = low_state.current_message_id
    harness.safe_balances.fail_accounts.add(harness.user.safe_account)

    with pytest.raises(ManualTopUpError, match="Could not refresh the Safe balance"):
        harness.fsm.prepare_manual_top_up(harness.user, Decimal("500"))

    persisted = harness.states.load(harness.user.telegram_user_id)
    assert persisted.state is BotState.LOW_PROMPT
    assert persisted.current_message_id == low_message_id
    assert persisted.notification_count == 1
    assert harness.telegram.removed_buttons == []


def test_consumed_confirmation_stays_cleared_if_telegram_notification_fails(
    harness_factory,
) -> None:
    harness = harness_factory(configured_user())
    harness.fsm.start(harness.user)
    harness.safe_balances.set_balance(harness.user.safe_account, "1000")
    prepared = harness.fsm.prepare_manual_top_up(harness.user, Decimal("500"))
    harness.telegram.forbid_operation(
        harness.user.telegram_user_id, "send_safe_tx_created"
    )

    with pytest.raises(TelegramForbiddenError):
        harness.fsm.callback_manual_top_up_confirm(
            harness.user,
            prepared.manual_top_up_message_id,
            prepared.manual_top_up_request_id,
        )

    persisted = harness.states.load(harness.user.telegram_user_id)
    assert persisted.state is BotState.MONITORING
    assert persisted.pending_safe_tx_id is None
    assert persisted.manual_top_up_request_id is None


def test_expired_confirmation_is_inert(harness_factory) -> None:
    harness = harness_factory(configured_user())
    harness.fsm.start(harness.user)
    harness.safe_balances.set_balance(harness.user.safe_account, "1000")
    prepared = harness.fsm.prepare_manual_top_up(harness.user, Decimal("500"))
    harness.clock.advance(601)

    state = harness.fsm.callback_manual_top_up_confirm(
        harness.user,
        prepared.manual_top_up_message_id,
        prepared.manual_top_up_request_id,
    )

    assert state.manual_top_up_request_id is None
    assert harness.safe.created_txs == []


def test_expired_confirmation_cleanup_failure_does_not_block_monitoring(
    harness_factory,
) -> None:
    harness = harness_factory(configured_user())
    harness.fsm.start(harness.user)
    harness.safe_balances.set_balance(harness.user.safe_account, "1000")
    harness.fsm.prepare_manual_top_up(harness.user, Decimal("500"))
    harness.clock.advance(601)

    async def fail_to_remove_buttons(_telegram_user_id, _message_id) -> None:
        raise RuntimeError("message is already gone")

    harness.telegram.remove_buttons = fail_to_remove_buttons

    state = harness.fsm.balance_tick(harness.user)

    assert state.state is BotState.LOW_PROMPT
    assert state.manual_top_up_request_id is None
    assert harness.states.load(harness.user.telegram_user_id).manual_top_up_request_id is None


def test_recovery_continues_when_top_up_menu_configuration_fails(tmp_path) -> None:
    user = configured_user()
    dispatcher, states, telegram, *_ = make_dispatcher(tmp_path, [user])
    telegram.forbid_operation(user.telegram_user_id, "configure_top_up_menu")

    recovered_user_ids = dispatcher.recover_missing_user_states()

    assert recovered_user_ids == [user.telegram_user_id]
    assert states.load(user.telegram_user_id).state is BotState.MONITORING


def test_recovery_resets_menu_when_manual_top_up_is_disabled(tmp_path) -> None:
    user = make_user()
    dispatcher, states, telegram, *_ = make_dispatcher(tmp_path, [user])
    states.save(
        UserState(
            telegram_user_id=user.telegram_user_id,
            state=BotState.MONITORING,
        )
    )

    dispatcher.recover_missing_user_states()

    assert telegram.reset_top_up_menus == [user.telegram_user_id]


def test_startup_recovery_discards_manual_top_up_confirmation(tmp_path) -> None:
    user = configured_user()
    dispatcher, states, telegram, _balances, safe, _private_keys, clock = (
        make_dispatcher(tmp_path, [user])
    )
    states.save(
        UserState(
            telegram_user_id=user.telegram_user_id,
            state=BotState.MONITORING,
            manual_top_up_request_id="request-before-restart",
            manual_top_up_amount=Decimal("500"),
            manual_top_up_expires_at=clock.now() + timedelta(minutes=10),
            manual_top_up_message_id=42,
        )
    )

    dispatcher.recover_missing_user_states()
    state = dispatcher.callback_manual_top_up_confirm(
        user.telegram_user_id,
        42,
        "request-before-restart",
    )

    assert state is not None
    assert state.manual_top_up_request_id is None
    assert state.manual_top_up_amount is None
    assert state.manual_top_up_message_id is None
    assert telegram.removed_buttons == [(user.telegram_user_id, 42)]
    assert safe.created_txs == []


@pytest.mark.parametrize("amount", ["0", "-1", "5000.000001", "5001", "NaN"])
def test_invalid_manual_amounts_are_rejected(harness_factory, amount: str) -> None:
    harness = harness_factory(configured_user())
    harness.fsm.start(harness.user)
    harness.safe_balances.set_balance(harness.user.safe_account, "10000")
    with pytest.raises(ManualTopUpError):
        harness.fsm.prepare_manual_top_up(harness.user, Decimal(amount))


def pending_harness(harness_factory):
    harness = harness_factory(configured_user())
    harness.fsm.start(harness.user)
    harness.balances.set_balance(harness.user.target_account, "1")
    low = harness.fsm.balance_tick(harness.user)
    state = harness.fsm.callback_top_up(harness.user, low.current_message_id)
    return harness, state


def test_refresh_final_clears_persisted_pending_before_balance_reload(harness_factory):
    from etherfi_bot.domain import SafeTxStatus

    harness, before = pending_harness(harness_factory)
    harness.safe.statuses[before.pending_safe_tx_id] = SafeTxStatus.FINAL
    sent = len(harness.telegram.messages)
    assert harness.fsm.refresh_safe_tx_status(harness.user) is False
    after = harness.states.load(harness.user.telegram_user_id)
    assert after.state is BotState.MONITORING
    assert after.pending_safe_tx_id is None
    assert after.tx_reminder_until is None
    assert after.notification_count == 0
    assert after.next_tick_at == before.next_tick_at
    assert after.last_balance_checked_at == before.last_balance_checked_at
    assert len(harness.telegram.messages) == sent
    harness.balances.fail_accounts.add(harness.user.target_account)
    with pytest.raises(ManualTopUpError, match="card balance"):
        harness.fsm.manual_top_up_context(harness.user)
    assert harness.states.load(harness.user.telegram_user_id).state is BotState.MONITORING


def test_refresh_pending_and_failure_preserve_state_then_allow_retry(harness_factory):
    from etherfi_bot.domain import SafeStatusRefreshError, SafeTxStatus

    harness, before = pending_harness(harness_factory)
    assert harness.fsm.refresh_safe_tx_status(harness.user) is True
    assert harness.states.load(harness.user.telegram_user_id) == before
    harness.safe.fail_status_for_txs.add(before.pending_safe_tx_id)
    with pytest.raises(SafeStatusRefreshError):
        harness.fsm.refresh_safe_tx_status(harness.user)
    assert harness.states.load(harness.user.telegram_user_id) == before
    harness.safe.fail_status_for_txs.clear()
    harness.safe.statuses[before.pending_safe_tx_id] = SafeTxStatus.FINAL
    assert harness.fsm.refresh_safe_tx_status(harness.user) is False
    assert harness.fsm.refresh_safe_tx_status(harness.user) is False
    assert len(harness.safe.status_checks) == 3


def test_refresh_missing_tx_id_does_not_unlock(harness_factory):
    from etherfi_bot.domain import SafeStatusRefreshError

    harness, state = pending_harness(harness_factory)
    state.pending_safe_tx_id = None
    harness.states.save(state)
    with pytest.raises(SafeStatusRefreshError):
        harness.fsm.refresh_safe_tx_status(harness.user)
    assert harness.states.load(harness.user.telegram_user_id) == state


@pytest.mark.asyncio
async def test_refresh_serializes_with_background_tick(harness_factory):
    import asyncio
    from etherfi_bot.domain import SafeTxStatus

    harness = harness_factory(configured_user())
    await harness.fsm.start(harness.user)
    state = harness.states.load(harness.user.telegram_user_id)
    state.state = BotState.SAFE_TX_PENDING
    state.pending_safe_tx_id = "pending"
    harness.states.save(state)
    entered, release = asyncio.Event(), asyncio.Event()

    async def status(_user, _tx):
        entered.set()
        await release.wait()
        return SafeTxStatus.FINAL

    harness.safe.get_tx_status = status
    refresh = asyncio.create_task(harness.fsm.refresh_safe_tx_status(harness.user))
    await entered.wait()
    tick = asyncio.create_task(harness.fsm.balance_tick(harness.user))
    await asyncio.sleep(0)
    assert not tick.done()
    harness.balances.set_balance(harness.user.target_account, "300")
    release.set()
    assert await refresh is False
    result = await tick
    assert result.state is BotState.MONITORING
    assert result.pending_safe_tx_id is None


def test_card_total_includes_each_configured_token(harness_factory) -> None:
    other = "0x" + "ab" * 20
    user = replace(configured_user(), additional_tokens=(("USDT0", other),))
    harness = harness_factory(user)
    harness.fsm.start(user)
    harness.balances.set_balance(user.target_account, "1.530575")
    harness.balances.set_balance(user.target_account, "80.765775", other)
    context = harness.fsm.manual_top_up_context(user)
    assert context.target_balance == Decimal("82.296350")
    assert context.token_balances == {"USDC": Decimal("1.530575"), "USDT0": Decimal("80.765775")}
