# ext-apps, vendored

`app-with-deps.js` is the MCP Apps view library, `@modelcontextprotocol/ext-apps` 1.7.5, file
`dist/src/app-with-deps.js` of the npm package, unchanged. `LICENSE` is the package's licence (MIT and
Apache-2.0, as its text explains), unchanged.

The download view (`../../download_view.py`) inlines it, so a host renders the view without fetching
anything from a CDN at run time.

Taken from `https://registry.npmjs.org/@modelcontextprotocol/ext-apps/-/ext-apps-1.7.5.tgz`, whose
sha512 matched the registry's published integrity:
`sha512-TjPH2S2y5UEGKhmI6+XGFuqfqOV4ppe1x6DA3txnUaEWkgtA4G5vo14jGKFZmegdkZ1H4QMLyujLvoU1BEdnAg==`.
`app-with-deps.js` has sha256
`5bc0452b9994217df506cb505af20e97e766700513afb7d0b45d255785bb051f`.

To update: download the new version's tarball, check its sha512 against `dist.integrity` in
`https://registry.npmjs.org/@modelcontextprotocol%2fext-apps/<version>`, copy the two files here,
update this note, and run the tests (`tests/test_hosted.py` checks the view still builds).
