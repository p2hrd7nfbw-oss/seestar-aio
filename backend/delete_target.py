"""Permanently delete one target's folder (lights, rejected, darks, stacks, ratings) from the capture folder.

Nothing goes to the recycle bin. The shared calibration library (_calibration) and everything else whose name starts
with "_" is not a target and is never touched, and neither is the sky atlas.
"""
import os
import shutil

import browse

KINDS = ("lights", "rejected", "darks", "stacks")
_FITS = (".fits", ".fit")


class Changed(RuntimeError):
    """The folder is not what the user was shown when they confirmed."""


def _is_target(capdir, name):
    """True if name is a real target folder directly inside the capture folder (not a link, not an app folder)."""
    if not name or name != os.path.basename(name) or name.startswith((".", "_")) or name in browse.SKIP:
        return False
    p = os.path.join(capdir, name)
    return os.path.isdir(p) and name in os.listdir(capdir) and os.path.realpath(p) == os.path.join(os.path.realpath(capdir), name)


def info(capdir, name):
    """What a target folder holds: {name, lights, rejected, darks, stacks, frames, files, bytes}. frames counts the
    exposures (lights, rejected lights and darks); stacks counts stack FITS files; files and bytes cover everything."""
    out = {"name": name, "files": 0, "bytes": 0, **{k: 0 for k in KINDS}}
    root = os.path.join(capdir, name)
    for d, _dirs, files in os.walk(root):
        top = os.path.relpath(d, root).split(os.sep)[0]
        for f in files:
            out["files"] += 1
            try:
                out["bytes"] += os.path.getsize(os.path.join(d, f))
            except OSError:
                pass
            if top in KINDS and f.lower().endswith(_FITS):
                out[top] += 1
    out["frames"] = out["lights"] + out["rejected"] + out["darks"]
    return out


def folders(capdir):
    """info() of every target folder, by name."""
    return [info(capdir, t) for t in sorted(os.listdir(capdir)) if _is_target(capdir, t)] if os.path.isdir(capdir) else []


def delete(capdir, name, expect_files):
    """Delete the target folder for good. expect_files is the file count the user confirmed; if it no longer matches,
    nothing is deleted and Changed is raised. Returns the info() of what was deleted."""
    if not _is_target(capdir, name):
        raise FileNotFoundError(f"No target folder called '{name}'")
    got = info(capdir, name)
    if got["files"] != expect_files:
        raise Changed(f"{name} changed since you were asked ({got['files']} files now, {expect_files} then). Nothing was deleted.")
    thumbs = browse.thumb_paths(capdir, name)
    # Rename first: Windows refuses if any file inside is open, so a folder in use is left whole instead of half deleted.
    tmp = os.path.join(capdir, f"_deleting_{name}")
    n = 1
    while os.path.exists(tmp):
        n += 1
        tmp = os.path.join(capdir, f"_deleting_{name}_{n}")
    try:
        os.rename(os.path.join(capdir, name), tmp)
    except OSError as e:
        raise RuntimeError(f"{name} is in use, so nothing was deleted. Close any program that has its files open and try again. ({e.strerror})")
    try:
        shutil.rmtree(tmp)
    except OSError as e:
        raise RuntimeError(f"Only part of {name} could be deleted. What is left is in captures/{os.path.basename(tmp)}. ({e.strerror})")
    for p in thumbs:
        try:
            os.remove(p)
        except OSError:
            pass
    return got
