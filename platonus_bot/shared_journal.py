"""Load a friend's journal only while the signed viewer remains authorized."""

from collections.abc import Awaitable, Callable
from typing import TypeVar

from .student_accounts import StudentAccount, StudentAccounts

Journal = TypeVar("Journal")


async def load_shared_journal(
    accounts: StudentAccounts,
    viewer_id: int,
    student_id: int,
    load: Callable[[StudentAccount], Awaitable[Journal]],
) -> Journal:
    account = accounts.for_viewer(viewer_id, student_id)
    if account is None:
        raise PermissionError("Журнал недоступен")
    journal = await load(account)
    if accounts.for_viewer(viewer_id, student_id) != account:
        raise PermissionError("Доступ к журналу изменился")
    return journal
