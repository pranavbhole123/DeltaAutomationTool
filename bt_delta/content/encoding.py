"""Decode depot text while preserving its byte-order mark when editing."""


def decode(data):
    """Read UTF-8 text and remember its encoding so edits preserve a leading byte-order mark."""
    return data.decode("utf-8-sig"), (
        "utf-8-sig" if data.startswith(b"\xef\xbb\xbf") else "utf-8"
    )
