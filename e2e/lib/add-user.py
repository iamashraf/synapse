"""Runs `python -m synapse.console users add` in the console container under a pty, because the command only takes a
password typed at a terminal. Usage: add-user.py <container> <name> <role>; the password is in env DEMO_PASSWORD.
Prints only `exit=<code>`: never the password and never the command's output."""
import os, pty, select, sys, time

container, name, role = sys.argv[1:4]
password = os.environ["DEMO_PASSWORD"]
pid, fd = pty.fork()
if pid == 0:
    os.execvp("podman", ["podman", "exec", "-i", "-t", container, "python", "-m", "synapse.console", "users", "add", name, "--role", role])
sent, buf, end = 0, b"", time.time() + float(os.environ.get("ADD_USER_TIMEOUT", "60"))
while time.time() < end:
    if not select.select([fd], [], [], 1)[0]:
        continue
    try:
        chunk = os.read(fd, 4096)
    except OSError:
        break
    if not chunk:
        break
    buf += chunk
    if b"password" in buf.lower() and sent < 2:  # each prompt gets the password once; buf is cleared after each answer
        sent += 1
        os.write(fd, password.encode() + b"\n")
        buf = b""
if time.time() >= end:  # the prompts never came: do not wait on the child for ever
    os.kill(pid, 9)
_, status = os.waitpid(pid, 0)
print(f"exit={os.waitstatus_to_exitcode(status)}")
