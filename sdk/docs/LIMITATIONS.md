# Known limitations

## Unicode case folding follows the Python runtime

The SDK uses Python's `str.casefold()` for case-insensitive search, folded query
lengths, search evidence validation, and revision path collision checks. Its
Unicode mappings depend on the Python runtime. Supported runtimes can therefore
disagree on matching and on whether two file paths collide.

For example, Python 3.11 uses Unicode 14.0.0 and leaves U+A7CB unchanged. Python
3.15 uses Unicode 17.0.0 and folds U+A7CB to U+0264. A case-insensitive search for
one character can match the other on Python 3.15 and miss it on Python 3.11.
Revision paths containing those characters can likewise pass collision checks on
one runtime and fail on another.

Use runtimes with the same Unicode version when consistent folding is required
across clients and backends. Case-sensitive searches compare exact code points.
