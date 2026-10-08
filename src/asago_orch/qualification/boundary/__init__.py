"""Boundary services between a tool and the outside world.

Each package run gets gateway accounting, an MCP recording proxy in front of
the target, and a judge proxy in front of the judge model. The tool sees only
loopback URLs and a placeholder judge key; the records land beside the
package's receipt.
"""
