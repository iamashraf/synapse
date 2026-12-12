# CA issuer switch: recovery after a crash

`pki.py renew --switch-issuer` makes the next CA the issuer in three writes (`previous.crt`, `ca.key`, `ca.crt`), then deletes `next.key` and `next.crt`. A crash between the key and the certificate leaves a pair that does not match. The CA then refuses to load and no certificate is issued until the folder is repaired. `next.*` survive until the very last step, so the repair is a copy.

## Check

Run in `<pki dir>/ca`. The two hashes must be equal.

```sh
cd "$SYNAPSE_PKI_DIR/ca"
openssl x509 -in ca.crt -noout -pubkey | openssl sha256; openssl pkey -in ca.key -pubout | openssl sha256
```

## Repair

Only when the hashes differ and `next.key` and `next.crt` still exist.

1. Stop the renewer (`pki.py watch`).
2. Copy the next CA over the issuer:
   `cp next.key ca.key && cp next.crt ca.crt && chmod 600 ca.key`
3. Run the check again. The hashes now match.
4. Delete `next.key` and `next.crt`. `previous.crt` is already written, so the old CA stays in the bundle.
5. Start the renewer and run `pki.py check`.

If `next.*` are gone the switch finished and the pair matches: nothing to repair. If they are gone and the pair does not match, restore the `ca` folder from the backup of `.secrets`.
