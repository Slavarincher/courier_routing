import tempfile
import unittest
from pathlib import Path

from es.auth import UserStore

COURIERS = {"Courier_Petrov": "Петров", "Courier_Sidorov": "Сидоров"}


class Auth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = UserStore(Path(self.tmp.name) / "users.json",
                               [{"login": "ivanova", "full_name": "Иванова Анна", "role": "dispatcher",
                                 "password": "dispatcher1"},
                                {"login": "petrov", "full_name": "Петров Илья", "role": "courier",
                                 "password": "courier1", "courier_id": "Courier_Petrov"}])

    def tearDown(self):
        self.tmp.cleanup()

    def test_login(self):
        self.assertIsNotNone(self.store.authenticate("ivanova", "dispatcher1"))
        self.assertIsNotNone(self.store.authenticate("IVANOVA", "dispatcher1"))
        self.assertIsNone(self.store.authenticate("ivanova", "wrong"))
        self.assertIsNone(self.store.authenticate("nobody", "dispatcher1"))

    def test_register_errors(self):
        user, err = self.store.register({"full_name": "Тест", "login": "a!", "password": "123",
                                         "password2": "1234", "role": "x"}, COURIERS)
        self.assertIsNone(user)
        self.assertEqual(set(err), {"full_name", "login", "password", "password2", "role"})
        _, err = self.store.register({"full_name": "Новый Курьер", "login": "ivanova", "password": "abc123",
                                      "password2": "abc123", "role": "courier",
                                      "courier_id": "Courier_Petrov"}, COURIERS)
        self.assertEqual(set(err), {"login", "courier_id"})

    def test_register_ok_and_persist(self):
        user, err = self.store.register({"full_name": "Сидоров Максим", "login": "sid", "password": "abc123",
                                         "password2": "abc123", "role": "courier",
                                         "courier_id": "Courier_Sidorov"}, COURIERS)
        self.assertFalse(err)
        again = UserStore(self.store.path, [])
        self.assertEqual(again.authenticate("sid", "abc123").courier_id, "Courier_Sidorov")
        self.assertNotIn("abc123", self.store.path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
