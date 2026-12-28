"""The login: what is saved, who gets in, and how wrong guesses are slowed down."""

import shutil
import threading
import time
import unicodedata

import pytest

from mediasleuth import login as login_module
from mediasleuth.login import (Login, TooManyGuesses, WrongLogin, hash_password, password_matches,
                               problems_with)
from mediasleuth.__main__ import main, reset_password
from mediasleuth.store import Store

P = "correct horse battery"
DAY = 24 * 3600


class Clock:
    now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def quick(request, monkeypatch):
    """The real work takes 0.3 seconds a guess."""
    if "real_work" not in request.keywords:
        monkeypatch.setattr(login_module, "WORK", 2 ** 4)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def login(tmp_path, clock):
    return Login(Store(tmp_path / "app.db"), clock)


@pytest.fixture
def ours(login):
    login.create("Alex", P)
    return login


def wrong(login, times):
    for _ in range(times):
        with pytest.raises(WrongLogin):
            login.sign_in("Alex", "not the password")


@pytest.mark.real_work
def test_saved_password_takes_real_work():
    saved = hash_password(P)
    assert saved.startswith("scrypt$131072$8$1$") and P not in saved
    assert password_matches(P, saved) and not password_matches(P + "x", saved)


def test_same_password_is_saved_differently_each_time():
    assert hash_password(P) != hash_password(P)


def test_neither_password_nor_sign_in_is_in_the_database(ours, tmp_path):
    token = ours.sign_in("Alex", P)
    everything = b"".join(file.read_bytes() for file in tmp_path.iterdir())
    assert b"Alex" in everything
    assert P.encode() not in everything and token.encode() not in everything


def test_only_one_account_can_be_made(login):
    assert not login.exists()
    assert login.create("a", P) and login.create("b", P) is None
    assert login.exists() and login.sign_in("a", P)
    with pytest.raises(WrongLogin):
        login.sign_in("b", P)


def test_accounts_made_at_the_same_moment(login):
    made = []
    threads = [threading.Thread(target=lambda n=n: made.append(login.create(f"user{n}", P))) for n in range(8)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert sum(token is not None for token in made) == 1


def test_creating_signs_in(login):
    assert login.user(login.create("  Alex ", P)) == "Alex"


@pytest.mark.parametrize("typed", ["Alex", " alex ", "ALEX"])
def test_capitals_and_spaces_in_the_username_dont_matter(ours, typed):
    assert ours.user(ours.sign_in(typed, P)) == "Alex"


@pytest.mark.parametrize("password", ["pässwörd-ünï", "🦊" * 10, " spaces both ends ", "\"<b>'quoted'</b>"])
def test_any_characters_work(login, password):
    login.create("Zoë <b>", password)
    assert login.sign_in(unicodedata.normalize("NFD", "zoë <b>"), unicodedata.normalize("NFD", password))
    with pytest.raises(WrongLogin):
        login.sign_in("zoë <b>", password + " ")


@pytest.mark.parametrize("username,password,again,field", [
    ("", P, P, "username"), ("   ", P, P, "username"), ("x" * 41, P, P, "username"),
    ("a\nb", P, P, "username"), ("a", "123456789", "123456789", "password"),
    ("a", "x" * 201, "x" * 201, "password"), ("Alexandria", "alexandria", "alexandria", "password"),
    ("a", P, P + "x", "again")])
def test_what_is_refused(username, password, again, field):
    assert list(problems_with(username, password, again)) == [field]


def test_what_is_fine():
    assert problems_with("x" * 40, "x" * 10, "x" * 10) == problems_with(" a ", "x" * 200, "x" * 200) == {}


def test_wrong_details_all_look_the_same(ours):
    for username, password in (("Alex", "nope"), ("Sam", P), ("", "")):
        with pytest.raises(WrongLogin) as error:
            ours.sign_in(username, password)
        assert str(error.value) == ""


def test_wrong_username_takes_as_much_work(ours, monkeypatch):
    worked = []
    monkeypatch.setattr(login_module, "password_matches", lambda *both: worked.append(both) or False)
    wrong(ours, 1)
    with pytest.raises(WrongLogin):
        ours.sign_in("Sam", P)
    assert len(worked) == 2


def test_sixth_guess_waits_even_if_right(ours, clock):
    wrong(ours, 5)
    with pytest.raises(TooManyGuesses) as error:
        ours.sign_in("Alex", P)
    assert error.value.seconds == 60
    clock.now += 59
    with pytest.raises(TooManyGuesses):
        ours.sign_in("Alex", P)
    clock.now += 1
    assert ours.sign_in("Alex", P)
    wrong(ours, 5)  # a right one gives all five back


def test_each_later_wrong_guess_waits_again(ours, clock):
    wrong(ours, 5)
    for _ in range(3):
        clock.now += 60
        wrong(ours, 1)
        with pytest.raises(TooManyGuesses):
            ours.sign_in("Alex", P)


def test_guesses_are_forgotten_after_a_quarter_of_an_hour(ours, clock):
    wrong(ours, 4)
    clock.now += 15 * 60
    wrong(ours, 5)


def test_a_clock_set_back_doesnt_lock_anyone_out(ours, clock):
    wrong(ours, 5)
    clock.now -= DAY
    assert ours.sign_in("Alex", P)


def test_guesses_sent_together_are_counted(ours, monkeypatch):
    checked, answers = [], []
    monkeypatch.setattr(login_module, "password_matches", lambda *both: checked.append(1) and False)

    def guess():
        try:
            ours.sign_in("Alex", "nope")
        except (WrongLogin, TooManyGuesses) as error:
            answers.append(type(error))
    threads = [threading.Thread(target=guess) for _ in range(40)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert len(checked) == 5 and answers.count(TooManyGuesses) == 35


def test_waiting_doesnt_bother_who_is_signed_in(ours):
    token = ours.sign_in("Alex", P)
    wrong(ours, 5)
    assert ours.user(token) == "Alex"


def test_stays_signed_in_until_90_days_without_a_visit(ours, clock):
    token = ours.sign_in("Alex", P)
    for days in (89, 89):
        clock.now += days * DAY
        assert ours.user(token) == "Alex"
    clock.now += 91 * DAY
    assert ours.user(token) is None


def test_visits_are_written_down_once_a_day(ours, clock, monkeypatch):
    token, written = ours.sign_in("Alex", P), []
    monkeypatch.setattr(ours._store, "use_session", lambda *both: written.append(both))
    for _ in range(3):
        ours.user(token)
    assert not written
    clock.now += DAY + 1
    ours.user(token)
    assert len(written) == 1


@pytest.mark.parametrize("token", [None, "", "nope", "x" * 5000, "\ud800"])
def test_made_up_cookies_are_nobody(ours, token):
    assert ours.user(token) is None


def test_signing_out_ends_only_that_one(ours):
    here, there = ours.sign_in("Alex", P), ours.sign_in("Alex", P)
    ours.sign_out(here)
    assert ours.user(here) is None and ours.user(there) == "Alex"


def test_still_signed_in_after_a_restart(ours, tmp_path, clock):
    token = ours.sign_in("Alex", P)
    again = Login(Store(tmp_path / "app.db"), clock)
    assert again.cookie == ours.cookie and again.user(token) == "Alex"


def test_two_data_folders_have_different_cookies(tmp_path):
    names = {Login(Store(tmp_path / name)).cookie for name in ("a.db", "b.db")}
    assert len(names) == 2 and all(name.startswith("mediasleuth_") and len(name) == 20 for name in names)


def test_new_password_signs_out_other_browsers(ours):
    here, there = ours.sign_in("Alex", P), ours.sign_in("Alex", P)
    ours.change(here, P, "Sam", "another long one")
    assert ours.user(here) == "Sam" and ours.user(there) is None
    assert ours.sign_in("sam", "another long one")
    with pytest.raises(WrongLogin):
        ours.sign_in("Sam", P)


def test_new_username_keeps_the_password_and_other_browsers(ours):
    here, there = ours.sign_in("Alex", P), ours.sign_in("Alex", P)
    ours.change(here, P, "Sam", "")
    assert ours.user(here) == ours.user(there) == "Sam" and ours.sign_in("Sam", P)


def test_wrong_current_password_counts_as_a_guess(ours):
    here = ours.sign_in("Alex", P)
    for _ in range(5):
        with pytest.raises(WrongLogin):
            ours.change(here, "nope", "Sam", "another long one")
    with pytest.raises(TooManyGuesses):
        ours.change(here, P, "Sam", "another long one")
    assert ours.user(here) == "Alex"


def test_a_full_disk_shuts_nobody_out(ours, clock):
    token = ours.sign_in("Alex", P)
    clock.now += 2 * DAY
    ours._store._db.execute("PRAGMA query_only = 1")
    assert ours.user(token) == "Alex"
    ours._store._db.execute("PRAGMA query_only = 0")
    assert ours.user(token) == "Alex" and ours._store.session(login_module._fingerprint(token)) == clock.now


def test_a_copied_data_folder_has_its_own_cookie(ours, tmp_path):
    ours._store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    (tmp_path / "copy").mkdir()
    shutil.copy(tmp_path / "app.db", tmp_path / "copy" / "app.db")
    assert Login(Store(tmp_path / "copy" / "app.db")).cookie != ours.cookie


@pytest.mark.parametrize("change", [False, True])
def test_password_that_changes_during_the_check_lets_nobody_in(ours, monkeypatch, change):
    here, real = ours.sign_in("Alex", P), login_module.password_matches

    def slow(password, saved):
        right = real(password, saved)
        ours._store.change_account("Alex", hash_password("another long one"))
        return right
    monkeypatch.setattr(login_module, "password_matches", slow)
    with pytest.raises(WrongLogin):
        ours.change(here, P, "Sam", "a third long one") if change else ours.sign_in("Alex", P)
    monkeypatch.setattr(login_module, "password_matches", real)
    assert not ours._store._rows("SELECT * FROM sessions") and ours.sign_in("Alex", "another long one")


def test_one_password_is_worked_out_at_a_time(ours, monkeypatch):
    token, real, busy, most = ours.sign_in("Alex", P), login_module._scrypt, [], []

    def slow(*values):
        busy.append(1)
        most.append(len(busy))
        time.sleep(0.02)
        busy.pop()
        return real(*values)
    monkeypatch.setattr(login_module, "_scrypt", slow)
    threads = [threading.Thread(target=ours.change, args=(token, P, "Alex", P + "!"))]
    threads += [threading.Thread(target=ours.sign_in, args=("Alex", P)) for _ in range(4)]
    monkeypatch.setattr(threading, "excepthook", lambda *_: None)  # who comes after the change is refused
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert len(most) >= 5 and max(most) == 1


# --- a forgotten password

NEW = "another long one"


def answers(*typed):
    left = list(typed)
    return lambda question: left.pop(0)


def test_reset_works_while_the_app_runs(ours, tmp_path):
    token = ours.sign_in("Alex", P)
    ours._store.set_setting("input_dir", "/somewhere")
    assert reset_password(tmp_path, answers(NEW, NEW)) == "Password changed for Alex. Every browser was signed out."
    assert ours.user(token) is None and ours.sign_in("Alex", NEW)
    with pytest.raises(WrongLogin):
        ours.sign_in("Alex", P)
    assert ours._store.get_setting("input_dir") == "/somewhere"


def test_after_a_reset_nobody_waits_for_earlier_guesses(ours, tmp_path):
    wrong(ours, 5)
    reset_password(tmp_path, answers(NEW, NEW))
    assert ours.sign_in("Alex", NEW)


def test_reset_asks_again_until_it_is_right(ours, tmp_path, capsys):
    reset_password(tmp_path, answers("short", "short", NEW, NEW + "x", "alex", "alex", NEW, NEW))
    said = capsys.readouterr().out
    assert "Username: Alex" in said and "Use at least 10 characters." in said
    assert "The two passwords aren’t the same. Type both again." in said and NEW not in said
    assert ours.sign_in("Alex", NEW)


def test_reset_makes_no_files(tmp_path):
    folder = tmp_path / "data"
    assert "There is no app data here" in reset_password(folder, answers())
    folder.mkdir()
    assert "There is no app data here" in reset_password(folder, answers())
    assert not list(folder.iterdir())


def test_reset_without_an_account(login, tmp_path):
    assert reset_password(tmp_path, answers()) == "There is no login yet. Open the app to create one."


def test_stopping_halfway_changes_nothing(ours, tmp_path, monkeypatch):
    def stop(question):
        raise KeyboardInterrupt
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").symlink_to(tmp_path)
    monkeypatch.setattr("mediasleuth.__main__.getpass", stop)
    with pytest.raises(SystemExit) as end:
        main(["reset-password"])
    assert "Nothing was changed" in str(end.value) and ours.sign_in("Alex", P)


@pytest.mark.parametrize("typed", [["reset"], ["--help"], ["reset-password", "Alex"]])
def test_anything_else_starts_nothing(typed, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mediasleuth.__main__.create_app", lambda *_: pytest.fail("started"))
    with pytest.raises(SystemExit) as end:
        main(typed)
    assert "reset-password" in str(end.value) and not list(tmp_path.iterdir())
