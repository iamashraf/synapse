"""wavs and voice: optional audio fixtures for headless calls, and one voiceprint. Both run the repo's scripts in throwaway containers."""
import subprocess
from pathlib import Path

from .core import Construct, Ctx, Item, StepFailed

WAV_DIR = "results/stack/wavs"
CLIPS = ("enrol-1.wav", "enrol-2.wav", "enrol-3.wav")  # DEMO_SET=generic of scripts/demo_caller_wavs.sh
CUSTOMER = "C2001"  # the first test caller of the sample bank


def run_script(args: list[str], env: dict[str, str], cwd: Path) -> int:
    """The script's exit code. Its output is dropped: it is a podman log, and a seed never prints more than its own lines."""
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, timeout=1800, check=False).returncode


def _wav_dir(ctx: Ctx) -> Path:
    return Path(ctx.env.get("SEED_WAV_DIR") or ctx.root / WAV_DIR)


def _env(ctx: Ctx, **more: str) -> dict[str, str]:
    return {**ctx.env, **more}


def _tts_env(ctx: Ctx) -> dict[str, str]:
    """Under mTLS the tts service wants a client cert: the agent identity's, unless PKI_DIR or TTS_URL is set. Same signal as scripts/stack.sh: STACK_MTLS, else the remembered choice."""
    if "PKI_DIR" in ctx.env or "TTS_URL" in ctx.env:
        return {}
    choice = ctx.root / "results" / "stack" / "choice.STACK_MTLS"
    mtls = ctx.env.get("STACK_MTLS") or (choice.read_text().strip() if choice.is_file() else "")
    pki = Path(ctx.env.get("SYNAPSE_PKI_DIR") or ctx.root / ".pki")
    return {"PKI_DIR": str(pki / "live" / "agent-client")} if mtls == "1" else {}


def wavs_plan(ctx: Ctx) -> list[Item]:
    d = _wav_dir(ctx)
    missing = [c for c in CLIPS if not (d / c).is_file()]
    return [Item("generic", "create", "missing " + ", ".join(missing), d) if missing else Item("generic", "unchanged", f"{len(CLIPS)} clips")]


def wavs_apply(ctx: Ctx, item: Item) -> None:
    code = run_script(["scripts/demo_caller_wavs.sh", str(item.data)], _env(ctx, DEMO_SET="generic", **_tts_env(ctx)), ctx.root)
    if code:
        raise StepFailed(f"scripts/demo_caller_wavs.sh exited {code} (is the stack up, with tts?)")


def _paths(ctx: Ctx) -> tuple[Path, Path]:
    base = Path(ctx.env.get("DEMO_VOICE_DIR") or ctx.root / ".secrets" / "demo")
    return base / "voiceprint" / "voiceprints.sealed", base / "voiceprint-key" / "key"


def voice_plan(ctx: Ctx) -> list[Item]:
    who = ctx.env.get("SEED_VOICE_CUSTOMER", CUSTOMER)
    store, key = _paths(ctx)
    if store.exists() != key.exists():
        return [Item(who, "invalid", "the voiceprint store and its key are out of step: move both folders aside")]
    if not store.exists():
        return [Item(who, "create", "no store yet", "enrol")]
    from synapse.callstate.voiceprints import VoicePrints
    try:
        enrolled = VoicePrints.load(store, key).has(who)
    except ValueError:
        return [Item(who, "invalid", "the store or its key is not readable")]
    return [Item(who, "unchanged")] if enrolled else [Item(who, "create", "store without this caller", "reenrol")]


def voice_apply(ctx: Ctx, item: Item) -> None:
    code = run_script(["scripts/demo_voice_enrol.sh", item.data, str(_wav_dir(ctx))],
                      _env(ctx, ENROL_CUSTOMER=item.label), ctx.root)
    if code:
        raise StepFailed(f"scripts/demo_voice_enrol.sh {item.data} exited {code}")


WAVS = Construct("wavs", "K", "optional synthetic caller audio (needs tts up)", wavs_plan, wavs_apply)
VOICE = Construct("voice", "S", "optional voiceprint for one test caller", voice_plan, voice_apply, requires=("wavs",))
