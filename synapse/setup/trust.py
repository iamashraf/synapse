from synapse.setup.ctx import Ctx


def keychain_trusted(ctx: Ctx) -> bool | None:
    """Whether the macOS keychain trusts the local CA; None off macOS."""
    if ctx.platform != "darwin":
        return None
    return ctx.run(["security", "verify-cert", "-c", str(ctx.paths.pki_dir / "ca/ca.crt"), "-p", "ssl"]).rc == 0
