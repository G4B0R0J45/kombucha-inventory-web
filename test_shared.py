"""Two workers, one FileStorage with shared=True.

This is the concurrency contract PgStorage relies on: the writer lock is
held, the history is reloaded, then the rule runs. Exactly one of two
simultaneous exits of the last bottles may succeed, and the other service
must see the write without sharing memory.

Run: python3 test_shared.py
"""
import tempfile
import threading

from fermentario import FileStorage, InventoryService


def _storage():
    storage = FileStorage(tempfile.mkdtemp())
    storage.shared = True
    return storage


def test_other_service_sees_the_write():
    storage = _storage()
    writer = InventoryService(storage)
    reader = InventoryService(storage)
    writer.load()
    reader.load()
    assert writer.add_flavor("Jamaica", 0).ok
    result = writer.register_movement(
        "Ana", "Jamaica", "entry", 10, lot_number="L-1")
    assert result.ok, result.message
    rows, _ = reader.inventory_rows()
    assert rows[0]["total"] == 10, rows
    assert reader.find_movement("1")["lot_number"] == "L-1"


def test_two_exits_only_one_wins():
    storage = _storage()
    setup = InventoryService(storage)
    setup.load()
    assert setup.add_flavor("Jamaica", 0).ok
    assert setup.register_movement(
        "Ana", "Jamaica", "entry", 10, lot_number="L-1").ok

    barrier = threading.Barrier(2)
    results = []

    def worker():
        service = InventoryService(storage)
        service.load()
        barrier.wait()
        results.append(service.register_movement(
            "Ana", "Jamaica", "exit", 10).ok)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results.count(True) == 1, results
    final = InventoryService(storage)
    final.load()
    rows, inconsistencies = final.inventory_rows()
    assert rows[0]["total"] == 0, rows
    assert inconsistencies == [], inconsistencies


if __name__ == "__main__":
    test_other_service_sees_the_write()
    test_two_exits_only_one_wins()
    print("ALL SHARED TESTS PASSED")
