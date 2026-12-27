# argus-iris is now vramstoker

The project was renamed. Install [**vramstoker**](https://pypi.org/project/vramstoker/) instead:

```bash
pip uninstall argus-iris
pip install --force-reinstall --no-deps vramstoker   # puts back the files both packages share
```

or, on a new machine, `pip install "vramstoker[server]"`.

This is the last release of `argus-iris`. It holds no code: it installs vramstoker, with the same extras, so
`pip install -U argus-iris` keeps working. The `argus-iris` command and the `IRIS_*` variables are still read for now,
and will be removed in a later vramstoker release. `import argus_iris` no longer works: the module is `vramstoker`.

[Upgrading from argus-iris](https://github.com/smk762/vramstoker/blob/dev/docs/upgrading-from-argus-iris.md) lists every
name that changed.
