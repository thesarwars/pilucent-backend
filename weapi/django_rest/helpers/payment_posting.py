"""Post a payment received against a customer's invoices.

Lifted out of `PrivateWeSalePaymentReceiveListSerializer.create` unchanged, so
the point of sale -- which takes one payment per tender at the till -- posts
exactly what the Receive Payment screen posts. The serializer still owns the
payload, the invoice allocation and the emails; this owns the money.
"""

from common.django_rest.helpers.balance_helpers import (
    action_for_side,
    balance_operation_for_action,
    update_opening_balance,
)
from journalio.choices import (
    JournalEntryConnectorKindChoices,
    JournalEntryConnectorRequestKindChoices,
    JournalEntryKindChoices,
    JournalEntryStatusChoices,
)
from journalio.django_rest.services.journals import JournalEntryService


def post_payment_receive(payment, *, receivable_account, created_by=None):
    """The customer owes `payment.total` less: credit the receivable, debit
    where the money landed, and journal both. Returns the journal entry."""
    customer, deposit_to, total = payment.customer, payment.deposit_to, payment.total
    connector_data = []
    update_opening_balance(
        customer,
        "debit",
        total,
        0,
    )

    # A payment received CREDITS the receivable -- the customer owes less --
    # and DEBITS wherever the money lands. Both sides are fixed by the
    # transaction and both accounts are user-chosen, so neither can be
    # assumed to be an asset.
    receivable_action = action_for_side(
        receivable_account.kind, JournalEntryConnectorKindChoices.CREDIT
    )
    update_opening_balance(
        receivable_account,
        balance_operation_for_action(receivable_action),
        total,
        0,
    )

    connector_data.append(
        (
            receivable_account,
            receivable_action,
            total,
            receivable_account.opening_balance,
            None,
        )
    )
    # `total`, not `deposit`. The balance move here used `deposit_total`
    # while the connector beside it, the entry's own amount and the
    # connector total all used `total` -- so on any payment where the two
    # payload fields differ, this account's stored balance moved by one
    # figure and its journal line recorded another.
    deposit_action = action_for_side(
        deposit_to.kind, JournalEntryConnectorKindChoices.DEBIT
    )
    update_opening_balance(
        deposit_to,
        balance_operation_for_action(deposit_action),
        total,
        0,
    )

    connector_data.append(
        (
            deposit_to,
            deposit_action,
            total,
            deposit_to.opening_balance,
            None,
        )
    )

    journal_entry = JournalEntryService.create_journal_entry(
        amount=total,
        status=JournalEntryStatusChoices.PUBLISHED,
        kind=JournalEntryKindChoices.SALE_PAYMENT_RECEIVE,
        is_transaction=False,
        is_journal_entry=True,
        company=payment.company,
        object=payment,
    )
    JournalEntryService.create_journal_entry_connector(
        connector_data=connector_data,
        total=total,
        request_kind=JournalEntryConnectorRequestKindChoices.CREATED,
        journal_entry=journal_entry,
        customer=customer,
        created_by=created_by,
    )
    return journal_entry
