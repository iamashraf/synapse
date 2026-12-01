# Connector hosts: do it by hand

One browser window, signed in as an admin. Addresses are from [demo.md](../demo.md#addresses).

## Steps

1. Open http://127.0.0.1:8900/ and sign in with the admin login from `secrets/demo-roster.md`. Open Tools.
2. Find the panel Connector registry. Expect the note "Connectors are registered by the owner from the shell." and a table of names, hosts and ports. Count the rows.
3. Press Add a host. In Name type `demo_host`. In Host type `example.invalid`. Leave Port at 443.
4. Expect the warning "Administrators cannot add hosts."
5. Press Ask to add this host. Expect "Not added. Only the owner can register hosts." and the code `egress_owner_only`.
6. Press Cancel. Expect the same number of rows.
7. Expect "Adding a host was refused" in "Actions in this session".
8. Open Audit log. Filter Action by `connectors.add` and press Apply filters. Expect a row for `connector:demo_host` with the outcome refused.

## Reset

Nothing to reset. The audit row stays.
