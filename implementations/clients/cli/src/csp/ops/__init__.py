"""Operations layer — pure functions over protocol types.

Functions here take explicit typed arguments and return protocol types. They
make no persistence decisions and import only from ``formats``/``identity``/
``providers``/``runtime``/``io`` (never ``workspace`` or ``workflow``).
"""
