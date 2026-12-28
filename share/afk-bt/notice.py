"""Show a notification with one button and print the action when it is pressed.

The AppArmor profile of notify-send in Ubuntu 26.04 blocks its buttons, so this
talks to the notification server itself. Exit status 3: no button was possible
and nothing was shown.
"""

import sys

NO_BUTTON = 3
CALL_TIMEOUT_MS = 3000
NAME = "org.freedesktop.Notifications"
PATH = "/org/freedesktop/Notifications"


def main(seconds, action, label, title, body):
    try:
        from gi.repository import Gio, GLib
    except (ImportError, ValueError):
        return NO_BUTTON

    loop = GLib.MainLoop()
    notice = None
    pressed = False

    def call(method, arguments, reply):
        return bus.call_sync(NAME, PATH, NAME, method, arguments, GLib.VariantType(reply),
                             Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None).unpack()

    def on_signal(_bus, _sender, _path, _interface, signal, parameters):
        nonlocal pressed
        values = parameters.unpack()
        if values[0] != notice:
            return
        if signal == "ActionInvoked" and values[1] == action:
            pressed = True
            loop.quit()
        elif signal == "NotificationClosed":
            loop.quit()

    def on_timeout():
        # Nobody would listen to the button any longer.
        try:
            call("CloseNotification", GLib.Variant("(u)", (notice,)), "()")
        except GLib.Error:
            pass
        loop.quit()
        return False

    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        if "actions" not in call("GetCapabilities", None, "(as)")[0]:
            return NO_BUTTON
        for signal in ("ActionInvoked", "NotificationClosed"):
            bus.signal_subscribe(NAME, NAME, signal, PATH, None, Gio.DBusSignalFlags.NONE, on_signal)
        (notice,) = call("Notify", GLib.Variant("(susssasa{sv}i)", (
            "AFK", 0, "dialog-information", title, body, [action, label], {}, -1)), "(u)")
    except GLib.Error:
        return NO_BUTTON
    GLib.timeout_add_seconds(int(seconds), on_timeout)
    loop.run()
    if pressed:
        print(action)
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
