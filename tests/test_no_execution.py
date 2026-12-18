"""Boundary 3: Open Dashboard never places, changes or cancels orders
(ROADMAP.md). These checks run over every connector, so a new one can't add
a way to trade, under any name, without failing here.

    python -m unittest discover -s tests -t .
"""

import inspect
import re
import unittest

import connectors
from connectors import base

# Words that would only appear in an interface for acting on an account.
# Reading positions isn't execution, but it is the nearest thing to it, so a
# capability for it must be a deliberate decision that edits this line.
EXECUTION = re.compile(r"order|execut|cancel|submit|place|buy|sell|position|transfer|withdraw",
                       re.I)


def capability_mixins():
    return [c for _, c in inspect.getmembers(base, inspect.isclass)
            if "capability" in vars(c)]


def public_methods(cls):
    return {n for n, _ in inspect.getmembers(cls, callable) if not n.startswith("_")}


def builtin_connectors():
    return [connectors.connector_class(name) for name in connectors.BUILTIN]


class NoExecution(unittest.TestCase):
    def test_no_capability_acts_on_an_account(self):
        for mixin in capability_mixins():
            self.assertNotRegex(mixin.capability, EXECUTION, mixin.__name__)
            for name in public_methods(mixin):
                self.assertNotRegex(name, EXECUTION, f"{mixin.__name__}.{name}")
        for name in public_methods(base.BrowserLogin):
            self.assertNotRegex(name, EXECUTION, f"BrowserLogin.{name}")

    def test_connectors_expose_only_capability_methods(self):
        # An allowlist, not a name search: whatever a method to trade were
        # called, it would be a public method no capability defines.
        for cls in builtin_connectors():
            allowed = public_methods(base.Connector)
            if issubclass(cls, base.BrowserLogin):   # logging in, not acting
                allowed |= public_methods(base.BrowserLogin)
            for mixin in capability_mixins():
                if issubclass(cls, mixin):
                    allowed |= public_methods(mixin)
            extra = public_methods(cls) - allowed
            self.assertFalse(extra, f"{cls.name} exposes {sorted(extra)}, which no capability "
                                    f"defines. Make them private (_name) or add a capability.")

    def test_every_builtin_connector_was_checked(self):
        self.assertEqual({c.name for c in builtin_connectors()}, set(connectors.BUILTIN))


if __name__ == "__main__":
    unittest.main()
