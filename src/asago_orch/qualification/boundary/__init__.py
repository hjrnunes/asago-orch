"""Boundary services between a tool and the outside world.

Each package run gets gateway accounting, an MCP recording proxy in front of
the target, and a shared model relay with gateway and judge legs. Judge clients
call the judge leg directly with its placeholder key; records land beside the
package's receipt.
"""
