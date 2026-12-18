# Reference

| Page | What's in it |
|---|---|
| [Command line](../getting-started/cli.md) | Every `sigint` command, with a real run of each |
| [Detectors](detectors.md) | Every detector with its kind, whether it's multivariate, and its parameters |
| [REST endpoints](rest.md) | Every service endpoint and what it does |
| [Asset templates](templates.md) | The built-in templates, their roles and the checks each one adds |
| [Benchmarks](benchmarks.md) | Which public datasets decide defaults, how scores are computed, the CI gate and the latest results |
| [Module stability](stability.md) | Which modules are stable, beta or experimental, and why |

The detector, REST and template pages are generated from the code by `tools/docs_reference.py`, so they match the
installed version. For Python signatures, use `help()` on any object; every public function has a docstring.
