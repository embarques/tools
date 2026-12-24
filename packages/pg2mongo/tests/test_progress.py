from pg2mongo.transfer.progress import TransferProgress, format_progress


def test_format_progress():
    assert format_progress(1, 10) == "[1/10] (10.0%)"
    assert format_progress(0, 0) == "[0]"


def test_transfer_progress_effective_target_with_limit():
    p = TransferProgress(label="Invoices", total=1000, limit=50, verbose=False)
    assert p._target == 50


def test_transfer_progress_prefix():
    p = TransferProgress(label="Invoices", total=100, verbose=True)
    p.current = 25
    assert p.prefix() == "[25/100] (25.0%)"


def test_completed_batches_advance_by_rows_without_changing_existing_steps():
    progress = TransferProgress(label="Activity", total=25, verbose=True)
    progress.step(emit=False, amount=20)
    progress.step(emit=False)
    assert progress.current == 21
    assert progress.prefix() == "[21/25] (84.0%)"


def test_iterator_counts_completed_work_and_does_not_count_interrupted_record(monkeypatch):
    from pg2mongo.transfer import progress as module
    from unittest.mock import MagicMock
    display = MagicMock()
    monkeypatch.setattr(module, "TransferProgress", MagicMock(return_value=display))
    records = module.progress_items([1, 2], label="Customers import")
    assert next(records) == 1
    display.step.assert_not_called()
    assert next(records) == 2
    display.step.assert_called_once_with(amount=1)
    records.close()  # The second transaction never completed.
    display.step.assert_called_once_with(amount=1)


def test_weighted_iteration_counts_completed_batch_rows(monkeypatch):
    from pg2mongo.transfer import progress as module
    from unittest.mock import MagicMock, call
    display = MagicMock()
    monkeypatch.setattr(module, "TransferProgress", MagicMock(return_value=display))
    assert list(module.progress_items([[1, 2], [3]], label="Containers import", total=3, weight=len)) == [[1, 2], [3]]
    assert display.step.call_args_list == [call(amount=2), call(amount=1)]
