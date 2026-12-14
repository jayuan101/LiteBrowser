"""Regression checks for popup focus and delayed replies on Windows.

Run with python scratch/test_popup.py. Uses real invisible windows on an STA
thread. No browser profile, network, mouse movement or external input.
"""
import ctypes
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from browser.popup import Popup  # noqa: E402
from browser.webview2 import ApartmentState, Drawing, Thread, ThreadStart, WinForms  # noqa: E402


def active(form):
    # Compare only our STA's windows even if another app is in the foreground.
    return ctypes.windll.user32.GetActiveWindow() == form.Handle.ToInt64()


def check():
    other, owner = WinForms.Form(), WinForms.Form()
    events = []
    # Supply the panel's size ourselves in place of its asynchronous HTML reply.
    panel = Popup(owner, SimpleNamespace(attach=lambda view: None), events.append)
    panel._in_front = active
    owner.Activated += lambda s, e: panel.hide()
    anchor = Drawing.Rectangle(100, 100, 40, 40)
    pump = WinForms.Application.DoEvents
    for form in (other, owner, panel.form):
        form.ShowInTaskbar = False
        form.Opacity = 0.0
    try:
        other.Show()
        owner.Show()
        pump()
        for view in ('menu', 'downloads', 'savepw', 'shields'):
            panel.show(view, {}, anchor)
            panel._place(240, 180)
            pump()
            assert active(panel.form)
            # This activation used to get interrupted by Hide() in Deactivate.
            owner.Activate()
            pump()
            assert active(owner), view
            assert not panel.visible
            assert events.pop() == {'panel': 'hidden', 'view': view}
            assert not events
        print('PASS returning to the page keeps the browser active and dismisses each panel once')

        panel.show('menu', {}, anchor)
        panel.hide()
        panel._place(240, 180)
        pump()
        assert not panel.visible and active(owner)
        print('PASS cancelling before the size reply prevents a late popup')

        panel.show('menu', {}, anchor)
        panel._place(240, 180)
        pump()
        other.Activate()
        pump()
        assert not panel.visible and active(other)
        panel.show('downloads', {}, anchor)
        panel._place(240, 180)
        pump()
        assert not panel.visible and active(other)
        print('PASS switching away does not bring the browser back')

        owner.Activate()
        panel.show('menu', {}, anchor)
        panel._place(240, 180)
        owner.Activate()
        panel.show('downloads', {}, anchor)
        panel._place(240, 180)
        pump()
        assert panel.visible and panel.view == 'downloads'
        assert active(panel.form)
        print('PASS delayed dismissal leaves a newly opened panel alone')
    finally:
        panel.form.Dispose()
        owner.Dispose()
        other.Dispose()


if __name__ == '__main__':
    errors = []

    def run():
        try:
            check()
        except Exception as exc:
            errors.append(exc)

    sta = Thread(ThreadStart(run))
    sta.SetApartmentState(ApartmentState.STA)
    sta.Start()
    while sta.IsAlive:
        sta.Join(200)
    if errors:
        raise errors[0]

