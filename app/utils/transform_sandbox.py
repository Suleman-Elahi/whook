"""Transform sandbox child entry point.

Kept in its own importable module so multiprocessing 'spawn' can re-import
it in the child regardless of how the parent was launched (worker.py, tests,
or an interactive session).
"""
from __future__ import annotations


def child_main(script: str, data_json: str, out) -> None:
    """Run the user transform, put (ok, payload, error) on the queue."""
    try:
        import json as _json
        from RestrictedPython import compile_restricted, safe_globals as _sg
        from RestrictedPython.Guards import guarded_iter_unpack_sequence, safer_getattr

        def _getitem_(obj, key):
            return obj[key]

        def _getiter_(obj):
            return obj

        script_globals = dict(_sg)
        script_globals["json"] = _json
        script_globals["_write_"] = lambda x: x  # read-only use is fine in-process
        script_globals["_getitem_"] = _getitem_
        script_globals["_getiter_"] = _getiter_
        script_globals["_getattr_"] = safer_getattr
        script_globals["_unpack_sequence_"] = guarded_iter_unpack_sequence
        byte_code = compile_restricted(script, "<transform>", "exec")
        local_env: dict = {}
        exec(byte_code, script_globals, local_env)
        transform_func = local_env.get("transform")
        if not callable(transform_func):
            out.put((False, None, "No callable 'transform(data)' defined"))
            return
        data = _json.loads(data_json)
        result = transform_func(data)
        out.put((True, _json.dumps(result), None))
    except Exception as e:  # noqa: BLE001 - surfaced to the request row
        try:
            out.put((False, None, f"{type(e).__name__}: {e}"))
        except Exception:
            pass
