# reminder_loop.py
# Background reminder checker. The terminal loop only checked reminders after
# an input arrived, which never happens on a headless server.
import threading
import time


def start_reminder_loop(check, say, socketio, interval=15):
    def loop():
        while True:
            try:
                for text in check():
                    msg = "Reminder: " + text
                    say(msg)
                    socketio.emit("voris_response", {"text": msg, "speak": True})
            except Exception as e:
                print("Reminder loop error: " + str(e))
            time.sleep(interval)

    threading.Thread(target=loop, daemon=True).start()
