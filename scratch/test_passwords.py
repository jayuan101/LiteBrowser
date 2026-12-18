"""Offline checks for browser/passwords.py - no network, no files left behind.

    python scratch/test_passwords.py
"""
import os
import sys
import tempfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, ROOT)
from browser import store  # noqa: E402
from browser.passwords import Passwords, matches  # noqa: E402

failures = 0


def check(name, ok, detail=''):
    global failures
    failures += not ok
    print(f'{"PASS" if ok else "FAIL"}  {name}' + ('' if ok else f'\n      {detail}'))


tmp = tempfile.mkdtemp(prefix='lite-passwords-')
path = os.path.join(tmp, 'passwords.json')

# add()/remember() encrypt with Windows DPAPI, which needs an interactive user profile; this
# account (running the test headless) has none, so stand in with a no-op "encryption" for it -
# hosts() and matching, which this file is about, never look at the encrypted bytes anyway.
patcher = mock.patch('browser.passwords._protect', lambda text: text)
patcher.start()


def fake_open(secret):
    if secret.startswith('LOCKED'):
        raise OSError('locked')
    return secret


mock.patch('browser.passwords._unprotect', fake_open).start()

# ---- the vault -------------------------------------------------------------
pw = Passwords(path)
check('empty vault has no hosts', pw.hosts() == set())
check('add saves a row', pw.add('https://www.twitch.tv/', 'me', 's3cret'))
check('count after add', pw.count() == 1)
check('duplicate add is refused', not pw.add('https://www.twitch.tv/', 'me', 's3cret'))
pw.add('https://vault.bitwarden.com/', 'me@example.com', 'hunter2')

# ---- hosts(): what keeps a site's cookies alive (app.py's cookie sweep) ----
check('hosts() has one entry per site, www dropped', pw.hosts() == {'twitch.tv', 'vault.bitwarden.com'})
check('a saved site keeps its cookie', store.host_keeps_cookie('www.twitch.tv', pw.hosts(), set()))
check('a saved site keeps its cookie (bare host)', store.host_keeps_cookie('twitch.tv', pw.hosts(), set()))
check('a site with no saved login does not', not store.host_keeps_cookie('tracker.io', pw.hosts(), set()))
check('combines with starred hosts like app.py does',
      store.host_keeps_cookie('example.com', {'example.com'} | pw.hosts(), set()))

# ---- persistence across restarts -------------------------------------------
pw2 = Passwords(path)
check('passwords survive restart', pw2.count() == 2)
check('hosts() survives restart too', pw2.hosts() == {'twitch.tv', 'vault.bitwarden.com'})

# ---- site matching for autofill --------------------------------------------
check('same host matches', matches('https://www.twitch.tv/login', 'https://www.twitch.tv/'))
check('a stranger does not match', not matches('https://www.twitch.tv/', 'https://evil.example/'))

# ---- logins Windows can no longer open --------------------------------------
v = Passwords(os.path.join(tmp, 'locked.json'))
S = 'https://shop.example/'
v.add(S, 'ann', 'LOCKED1')
v.add('https://www.shop.example/', 'ann', 'good')
v.add('https://mail.example/', 'bob', 'LOCKED2')
v.add('https://blank.example/', '', 'LOCKED3')
v.add('https://blank2.example/', '', 'same-pw')
check('the passwords page knows which are locked, and gets no secrets',
      [r['locked'] for r in v.items()] == [True, False, True, True, False] and all('pw' not in r for r in v.items()))
check('a site saved twice: the copy that opens is used', v.logins_for(S)[0]['url'] == 'https://www.shop.example/')
check('locked() for the key panel', v.locked('https://mail.example/', 'bob') and not v.locked('https://www.shop.example/', 'ann')
      and not v.locked('https://none.example/', 'x'))
check('signing in again: an update is offered, and replaces the locked copy',
      v.status('https://mail.example', 'bob', 'new') == 'changed' and v.remember('https://mail.example', 'bob', 'new')
      and v.status('https://mail.example', 'bob', 'new') == 'same' and v.count() == 5)
v.add('https://csv.example/', 'cy', 'LOCKED4')
check('importing again replaces a locked copy, never a good one',
      v.add('https://csv.example/', 'cy', 'back') and v.reveal('https://csv.example/', 'cy') == 'back'
      and not v.add('https://csv.example/', 'cy', 'other') and v.reveal('https://csv.example/', 'cy') == 'back')
for site, secret in (('blank', 'typed'), ('blank2', 'same-pw')):
    n = v.count()
    v.remember(f'https://{site}.example', 'dee', secret)
    check(f'{site}: a login saved without a username gets it, no second row',
          v.count() == n and [r['user'] for r in v.logins_for(f'https://{site}.example/')] == ['dee'])
check('no username on the page: the only login of the site is meant', v.user_for('https://mail.example', '', 'x') == 'bob')
v.remember('https://mail.example', 'eve', 'eves')
check('... with two, the one with that password, else none',
      v.user_for('https://mail.example', '', 'eves') == 'eve' and v.user_for('https://mail.example', '', 'x') == '')
check('a username that was typed is kept', v.user_for('https://mail.example', 'zoe', 'eves') == 'zoe')
bad = os.path.join(tmp, 'cut.json')
with open(bad, 'w') as f:
    f.write('[{"url": "https://a.exa')
v = Passwords(bad)
v.add(S, 'ann', 'x')
check('a damaged file is set aside, not wiped', open(bad + '.damaged').read().startswith('[{"url"') and Passwords(bad).count() == 1)

print(f'\n{failures} failure(s)')
sys.exit(1 if failures else 0)
