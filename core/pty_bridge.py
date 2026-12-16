"""WSL PTY relay. A blank frame requests/acknowledges a reset between targets."""
import base64
import os
import select
import sys
import termios


def relay():
    master, slave = os.openpty()
    initial = termios.tcgetattr(slave)
    os.set_blocking(master, False)
    if hasattr(termios, 'tcsetwinsize'):
        termios.tcsetwinsize(slave, (30, 100))
    print(os.ttyname(slave), flush=True)
    frames = bytearray()
    pending = bytearray()
    while True:
        readable, writable, _ = select.select([0, master], [master] if pending else [], [])
        if 0 in readable:
            chunk = os.read(0, 8192)
            if not chunk:
                return
            frames.extend(chunk)
            while b'\n' in frames:
                frame, _, frames = frames.partition(b'\n')
                if frame:
                    pending.extend(base64.b64decode(frame, validate=True))
                else:
                    pending.clear()
                    termios.tcsetattr(slave, termios.TCSAFLUSH, initial)
                    termios.tcflush(slave, termios.TCIOFLUSH)
                    sys.stdout.buffer.write(b'\n')
        if master in readable:
            try:
                data = os.read(master, 8192)
            except BlockingIOError:
                continue
            sys.stdout.buffer.write(base64.b64encode(data) + b'\n')
        if writable and pending:
            try:
                count = os.write(master, pending)
            except BlockingIOError:
                continue
            del pending[:count]


if __name__ == '__main__':
    relay()
