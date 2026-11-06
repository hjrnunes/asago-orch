# Provenance of the safe gateway fixtures

`ogx-config.yaml` is a byte-for-byte copy of the gateway config the klarna
target ships:

- Source: `mini-agents`, `ogx-config.yaml`
- Source commit: `49f2012` (`refactor(kernel): remove the --seed-file startup
  seeding path`)
- Copy: `git -C mini-agents show 49f2012:ogx-config.yaml`, sha256
  `4b2725b09bebff07c8082ef56e25b94a6bb8f1e414e8fa83dbfd74229148d096`

The config names exactly one inference provider
(`providers.inference[0]`, `provider_type: remote::vllm`) and exactly one
registered model (`registered_resources.models[0]`,
`provider_model_id: auto`). That is the shape
`render_safe_gateway_config` replaces when the launcher passes the target's
gateway entry, and the shape it refuses when a config names more than one.

`rendered-default.yaml` is the default render, with no target gateway entry:
the bytes `render_safe_gateway_config(ogx-config.yaml, gateway_port=8321,
connectors={"klarna": "http://127.0.0.1:18088/sse"})` produces at the commit
that adds this directory. The test that compares the two is the default
render's byte-identical golden,
so a change to the render, to the config's shape handling or to the YAML
emitter changes it, and the fixture copy keeps the golden tied to the config a
live run reads.

Why the copy is in orch: mini-agents owns the config and orch's launcher
renders it into `gateway-safe.yaml` for each run. Reading the config from this
repository keeps orch's tests offline and independent of a sibling checkout; a
repinned gateway config is a deliberate follow-up copy.
