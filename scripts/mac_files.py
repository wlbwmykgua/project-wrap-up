"""Small macOS adapters. No Finder scripting, permanent deletion or overwrite fallback."""
import ctypes as C
import os
from pathlib import Path
import sys


def move_exclusive(source, target):
    if sys.platform != "darwin":
        raise OSError("Moves require macOS renamex_np")
    call = C.CDLL(None, use_errno=True).renamex_np
    call.argtypes = (C.c_char_p, C.c_char_p, C.c_uint)
    call.restype = C.c_int
    if call(os.fsencode(source), os.fsencode(target), 4):  # RENAME_EXCL
        number = C.get_errno()
        raise OSError(number, os.strerror(number), str(target))


def copy_extras(source_fd, target_fd):
    """Preserve macOS ACLs and extended attributes when replacing a summary."""
    call = C.CDLL(None, use_errno=True).fcopyfile
    call.argtypes = (C.c_int, C.c_int, C.c_void_p, C.c_uint)
    call.restype = C.c_int
    if call(source_fd, target_fd, None, 5):  # COPYFILE_ACL | COPYFILE_XATTR
        number = C.get_errno()
        raise OSError(number, os.strerror(number))


def trash(source):
    """Use Foundation's trashItemAtURL:resultingItemURL:error:, including collision handling."""
    if sys.platform != "darwin":
        raise OSError("Trash requires macOS")
    C.CDLL("/System/Library/Frameworks/Foundation.framework/Foundation")
    objc = C.CDLL("/usr/lib/libobjc.A.dylib")
    ptr, string = C.c_void_p, C.c_char_p
    get_class = C.CFUNCTYPE(ptr, string)(("objc_getClass", objc))
    selector = C.CFUNCTYPE(ptr, string)(("sel_registerName", objc))

    def send(receiver, method, *args, result=ptr, types=()):
        # objc_msgSend requires a concrete prototype on arm64.
        fn = C.CFUNCTYPE(result, ptr, ptr, *types)(("objc_msgSend", objc))
        return fn(receiver, selector(method), *args)

    pool = send(get_class(b"NSAutoreleasePool"), b"new")
    try:
        name = send(get_class(b"NSString"), b"stringWithUTF8String:", os.fsencode(source),
                    types=(string,))
        if not name:
            raise ValueError("Invalid UTF-8 in filename")
        url = send(get_class(b"NSURL"), b"fileURLWithPath:", name, types=(ptr,))
        manager = send(get_class(b"NSFileManager"), b"defaultManager")
        output, err = ptr(), ptr()
        ok = send(manager, b"trashItemAtURL:resultingItemURL:error:", url,
                  C.byref(output), C.byref(err), result=C.c_bool,
                  types=(ptr, C.POINTER(ptr), C.POINTER(ptr)))
        if not ok:
            detail = send(send(err, b"localizedDescription"), b"UTF8String", result=string)
            raise OSError(os.fsdecode(detail or b"Trash unavailable"))
        path = send(send(output, b"path"), b"fileSystemRepresentation", result=string)
        if not path:
            raise OSError("Trash returned no destination. Inspect the receipt before retrying.")
        return Path(os.fsdecode(path))
    finally:
        send(pool, b"drain", result=None)
