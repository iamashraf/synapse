# Point a line and roll back: do it by hand

You need a test-only line on a flow with two bindable versions. The spec makes both: the flow `bd04_point` by API and the line `bd04_line` with the CLI. Use the admin with supervisor rights: the plain admin sees "Not available" on Lines. Addresses are from [demo.md](../demo.md#addresses).

## Steps

1. Open http://127.0.0.1:8900/ and sign in with `demo-admin-sup` from `secrets/demo-roster.md`. Open Lines.
2. Find the row of the test line. Expect `bd04_point v1` and "Test calls only".
3. Press Change version for that row. Pick version v2 and read the sentence "will run bd04_point v2 instead of bd04_point v1".
4. Press Switch to v2. Expect "updated." and the row on v2.
5. Open the dialog again and pick v1. Expect "This goes back to an earlier version of the same flow."
6. Press Roll back to v1. Expect the row on v1.

## Reset

The take ends with the line on v1. If a failed take left it on v2, repeat steps 3 to 6 with the versions swapped. To remove the line: `python -m synapse.flow unbind bd04_line`.
