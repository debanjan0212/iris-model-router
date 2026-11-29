# Contributing

1. Branch from `main`: `feature/<what>` or `fix/<what>`. `main` only changes through a pull request.
2. `make install`, make your change, `make check`.
3. A change to what is refused, counted or logged comes with a test that shows it.
4. The `ci` and `security` checks must be green.

No keys in the repository, in tests either. Tests build their stand-in keys when they run. Tests never call a real provider.
