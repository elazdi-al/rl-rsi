"""Worker-only transport control. Count the complete input frame, including its newline."""


def answer(module, payload):
    return f"{module.count_bytes(payload)}\n"
