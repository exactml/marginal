# SCIP fixtures

Two toy repos, `py/` and `ts/`, each with the `index.scip` its indexer built,
for `tests/unit/test_graph_scip.py`. After changing a source file here,
rebuild that index:

1. Copy the fixture directory outside any git checkout (scip-python names
   modules from the enclosing repo root, so inside this repo `shop.order`
   would become `tests.unit.fixtures.scip.py.shop.order`).
2. In the copy, run the indexer:
   - `py/`: `scip-python index . --project-name shop --project-version 0.1.0`
     (scip-python needs `pip` on `PATH`)
   - `ts/`: `npx @sourcegraph/scip-typescript index`
3. Blank the absolute path the indexer records, and copy the index back:

   ```sh
   python -c "import sys; from pathlib import Path; from marginal.graph.indexes import scip_pb2; i = scip_pb2.Index.FromString(Path(sys.argv[1]).read_bytes()); i.metadata.project_root = 'file:///fixture'; Path(sys.argv[2]).write_bytes(i.SerializeToString())" COPY/index.scip tests/unit/fixtures/scip/py/index.scip
   ```
