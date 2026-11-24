"""Version identifiers. Package version and serialized schema versions are independent."""

__version__ = "0.1.0"

#: Identifies the verification runtime semantics recorded in receipts.
RUNTIME_VERSION = "basecognition-core/0.1.0"

#: Expression dialect pinned for contract assertions (see docs/adr/0002).
EXPRESSION_DIALECT = "cel-subset/1 (cel-python 0.5.0)"
