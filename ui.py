import os


def ask_yes_no(prompt, default=False):
    suffix = " [Y/n]: " if default else " [y/N]: "
    while True:
        answer = input(prompt + suffix).strip().lower()
        if not answer:
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print("Please answer y or n.")


def clean_name(value):
    """Drops quotes and folders, e.g. 'file.bin"' -> 'file.bin'."""
    return os.path.basename(value.strip().strip("\"' "))


def fmt_time(seconds):
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}m {secs:02d}s"