"""The customer gateway: the only server the customer help page talks to. An allow-list of /customer routes in front of call-state's
public call surface; no staff code, no staff routes, and the call's keypad token never leaves this process."""
