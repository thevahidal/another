# Changelog

## [0.9.1](https://github.com/thevahidal/another/compare/v0.9.0...v0.9.1) (2026-12-10)


### Bug Fixes

* the built-in database uses half the memory per row and reads in key order without sorting, writes share round trips with their reads ([a501c13](https://github.com/thevahidal/another/commit/a501c132f5903530b37942fdeff711733ee5cad7))


### Documentation

* benchmark from GitHub's runner with each container on its own core ([fc1e143](https://github.com/thevahidal/another/commit/fc1e143e1721fbee0322cbeda2e1931d938e8bcc))
* benchmark numbers after shared round trips and key-only reads ([621fab4](https://github.com/thevahidal/another/commit/621fab4f0c82d859e12651e23af64a219022af95))

## [0.9.0](https://github.com/thevahidal/another/compare/v0.8.0...v0.9.0) (2026-12-10)


### Features

* native database indexes the columns that queries compare with == ([f274f22](https://github.com/thevahidal/another/commit/f274f221ae511a82e6114225de96e9f1fde7acd1))
* native writes share disk flushes, and stop if a flush fails ([eb480ca](https://github.com/thevahidal/another/commit/eb480ca37a7a24f5c935b08ecfa6bf93c480103a))


### Bug Fixes

* group commit stops writes after a failed flush, workflow checkout, benchmark text ([afd2511](https://github.com/thevahidal/another/commit/afd2511ea52564bc3627f35e1c8918492e605162))


### Documentation

* benchmark as ratios and dot plots, CI benchmark job with the release PR ([927b5f6](https://github.com/thevahidal/another/commit/927b5f686e4ffb9d1d2279f4b4adb4368ba4ff50))
* benchmark from GitHub's runner, page text matches the numbers ([e4f9165](https://github.com/thevahidal/another/commit/e4f9165a84f19b9713d26f6e6da81476079e288f))
* benchmark route tabs hide the other routes ([72b73b4](https://github.com/thevahidal/another/commit/72b73b486bbbffce67d152a65b0c0e6d6fd9d156))
* blog benchmark results on the website, fix stale link ([83900f1](https://github.com/thevahidal/another/commit/83900f1cf76cdd169b6009f9795c5b2baec9072f))
* correct benchmark claims after review ([5d76901](https://github.com/thevahidal/another/commit/5d76901e91b5f85d7c4776616e154e63a1ba1e73))
* re-run benchmark with stricter checks, publish p99 ([dcb7670](https://github.com/thevahidal/another/commit/dcb76707edb09930745a731253c1d7187fdd9c6a))
* say the benchmark predates native indexes ([2096308](https://github.com/thevahidal/another/commit/2096308a7baf94f82f36240e7e761f56f1463e50))
* simpler benchmark display, one chart on the landing page, servers table and database comparison ([e7ccea5](https://github.com/thevahidal/another/commit/e7ccea51b3d4ed1b26ba389ca37b7dd1592e8f49))

## [0.8.0](https://github.com/thevahidal/another/compare/v0.7.0...v0.8.0) (2026-12-09)


### Features

* built-in native database, the default for apps that only call Models ([30c4cd3](https://github.com/thevahidal/another/commit/30c4cd36c6eade3a9ea849a7b425622d1d9672c0))
* Create[Model] body keeps the model's constraints, create(body), validate with constraints in the docs ([3e2e7b2](https://github.com/thevahidal/another/commit/3e2e7b24843299124917f91c87458d71a9812b4b))
* db diff, apply and check compare the models with the live database ([96bffee](https://github.com/thevahidal/another/commit/96bffee4218ccddbd1fbf84a331d80da5353b442))


### Bug Fixes

* native log survives failed writes and cut characters, no decimal sort or key, Create drops annotated int keys ([bb3af8b](https://github.com/thevahidal/another/commit/bb3af8bdb437271f1aea8809fddca14720abf62b))

## [0.7.0](https://github.com/thevahidal/another/compare/v0.6.0...v0.7.0) (2026-12-09)


### ⚠ BREAKING CHANGES

* set the database in code with Another(database=Postgres(...)), no environment variables

### Features

* Column maps an attribute to another column name, clear error for reserved names ([56d91b5](https://github.com/thevahidal/another/commit/56d91b5f6f7cfb6974e79c6778f430c17dffc760))
* set the database in code with Another(database=Postgres(...)), no environment variables ([a79ec86](https://github.com/thevahidal/another/commit/a79ec86c84b9c2beebf628e01a64442fbea0d003))

## [0.6.0](https://github.com/thevahidal/another/compare/v0.5.0...v0.6.0) (2026-12-09)


### ⚠ BREAKING CHANGES

* raise HTTPError subclasses instead of abort, and move queries to another.db

### Features

* build the engine for Windows and stop the server without Unix sockets ([091d4d0](https://github.com/thevahidal/another/commit/091d4d0eb8c94d6830aa79d469487cadaf5b2fd1))
* check Length, Range, Pattern and Email constraints on input ([84ef58c](https://github.com/thevahidal/another/commit/84ef58c77293beaddc6f842ae87bd02958bea96f))
* Model classes compile get, filter, create, update and delete to SQL ([b57fbc6](https://github.com/thevahidal/another/commit/b57fbc6c50b82a64dbfd699f041c2f478e46b918))
* raise HTTPError subclasses instead of abort, and move queries to another.db ([f69ba54](https://github.com/thevahidal/another/commit/f69ba542e6db085bd1a7077cdd64269f63eff468))
* read headers, cookies and bearer tokens as typed inputs ([b67210f](https://github.com/thevahidal/another/commit/b67210f14e5f758c086f6e65c324533029be6745))


### Bug Fixes

* ORM skip rule only under and, first with limit, optional constrained inputs, Rust regex syntax ([635bfe7](https://github.com/thevahidal/another/commit/635bfe7eadf767af311568c1fc8cf17c0346bbc4))


### Documentation

* describe raise, inputs, validation and models ([065aaaf](https://github.com/thevahidal/another/commit/065aaafbb35c60e0d0e5fdb1445566e19b4a8ef0))
* drop machine details, require PG_BIN ([2ee0b2a](https://github.com/thevahidal/another/commit/2ee0b2a30fc5944db9527a7c574204e07f135483))
* lead the README Postgres example with models ([1a08500](https://github.com/thevahidal/another/commit/1a08500a01f5c5bb7bc856dd8ded74a4b2abcb4b))
* say how to configure the database in the README ([aafd6d4](https://github.com/thevahidal/another/commit/aafd6d46cfa8e2061817063a9d4849861d085f4c))
* Windows support and header inputs in the contract ([6fbc6d3](https://github.com/thevahidal/another/commit/6fbc6d31e5ff75f626e214caebe7da71169a02de))

## [0.5.0](https://github.com/thevahidal/another/compare/v0.4.2...v0.5.0) (2026-12-09)


### ⚠ BREAKING CHANGES

* add execute and remove the 0.4 handler syntax
* return typed values from handlers
* run every handler on the engine

### Features

* add execute and remove the 0.4 handler syntax ([e59d30c](https://github.com/thevahidal/another/commit/e59d30c80666f11b34a8dee010fb8b9dd005db6d))
* add float, Decimal, date, datetime, UUID, Literal and arrays ([ce94e6f](https://github.com/thevahidal/another/commit/ce94e6fe10a60841d67f4e3b07163db5f0c2252e))
* answer missing when execute changes no rows ([61e3e83](https://github.com/thevahidal/another/commit/61e3e83ae9034604b30da4c74823b8e2a8cc15c1))
* answer requests in the same process with Engine ([805ad8d](https://github.com/thevahidal/another/commit/805ad8df233f48662d49316c86c9e500cb330665))
* compile expressions, names and constants ([2e217e5](https://github.com/thevahidal/another/commit/2e217e5f6f69411e0b38b5ed37769ffcbc24a139))
* compile typed output from IR version 5 ([2298f3e](https://github.com/thevahidal/another/commit/2298f3ebe3c2e4eb101f5fbf166e86bf783f0a69))
* compute expressions and keep locals ([6df3d77](https://github.com/thevahidal/another/commit/6df3d775001fb1dfdfa0620cf44225e82fbaa448))
* execute once for each item of a list ([10aa50f](https://github.com/thevahidal/another/commit/10aa50f9f7a5e349f76d22f149bb371151ea347f))
* fill missing nested fields from their defaults ([dccd16d](https://github.com/thevahidal/another/commit/dccd16df605b358be48486d6dac669a1126c24d8))
* float type in inputs, rows, outputs and expressions ([3dcff9e](https://github.com/thevahidal/another/commit/3dcff9ea313d7b2cbe7feb4a4d7896ee23375ee3))
* read and write dates, times, UUID and Decimal in the engine ([9dfe619](https://github.com/thevahidal/another/commit/9dfe619962eb998faefe08a6688b7d8dd71dbb27))
* read nested dataclasses and lists from the body ([6151325](https://github.com/thevahidal/another/commit/6151325f4aadcd46b45186c420dd7cc3e773f48e))
* read nested dataclasses and lists from the body ([8706037](https://github.com/thevahidal/another/commit/8706037476503fb413d64fa581193533b6408498))
* read rows with one, maybe and many ([e8728e3](https://github.com/thevahidal/another/commit/e8728e398e626bb9ee4230dd27d6967ba076bb3d))
* read typed rows with fetch ([31760da](https://github.com/thevahidal/another/commit/31760da2ca5f65508c1c3c0581b62005ece32cd9))
* resume handlers after dependent queries ([294ee9d](https://github.com/thevahidal/another/commit/294ee9da8b31b70a795e319648675248b8a119e9))
* return typed values from handlers ([25e3163](https://github.com/thevahidal/another/commit/25e316343fed054a774325e5d1ebfdec4846cccc))
* roll back everything in rollback mode ([ef5f4bf](https://github.com/thevahidal/another/commit/ef5f4bf60aaeb69fedd436e0b57352b8f501f3fe))
* run dependent queries, together where they can be ([d1027dd](https://github.com/thevahidal/another/commit/d1027dd8c31c86ac696f4c4ab906627e4ddc892d))
* run each write handler as one transaction ([5c73d70](https://github.com/thevahidal/another/commit/5c73d700d1df5a621a65cd8fefa57f95ade1dcf1))
* run every handler on the engine ([6c6129b](https://github.com/thevahidal/another/commit/6c6129b0694aa00b98a8dc85584dd3480b1a3d41))
* run execute over a list and roll back TestClient's writes ([8adefd4](https://github.com/thevahidal/another/commit/8adefd4587b32da801fea90b98c105876cfa1a61))
* ship type hints with the package ([3a93002](https://github.com/thevahidal/another/commit/3a930028a5740770cf8e9d2c6c6d507fd4089dd9))
* write conditions as values ([957b291](https://github.com/thevahidal/another/commit/957b291f6c3734783873efbb8afa167a1bc0448c))
* write list values ([ca195fc](https://github.com/thevahidal/another/commit/ca195fc8a03fb3880daffa8c12b1a8f010bed167))


### Bug Fixes

* allow closing the engine from its own thread ([5d723a1](https://github.com/thevahidal/another/commit/5d723a16961e182aeb593d4655db268d02a1eddf))
* answer query failures in source order ([978a1f0](https://github.com/thevahidal/another/commit/978a1f072a52f468c46366ce605b94a32d14a3b8))
* close gaps in hints, dataclasses and floats ([101d40f](https://github.com/thevahidal/another/commit/101d40f311adcc1537cef4591571526a11c08b4f))
* close gaps in hints, dataclasses and floats ([d2d751e](https://github.com/thevahidal/another/commit/d2d751e962c556162e3b182e2f0583730e26b054))
* compare Decimal only for equality, as the engine does ([2d2adf2](https://github.com/thevahidal/another/commit/2d2adf2e63de25247ad14552b8f084ede658bb73))
* keep legal path characters and let forked children exit quietly ([a2c1561](https://github.com/thevahidal/another/commit/a2c15615326574e782a365e9b4f89f5d4929cc21))
* leave the engine alone in a forked child ([b6bbbb1](https://github.com/thevahidal/another/commit/b6bbbb1c3b160e28c1e623082819c03f6c268b63))
* leave the SQL out of startup errors that name a line ([cc37d48](https://github.com/thevahidal/another/commit/cc37d485adeb93c5d1add601a7907b2314df6288))
* make HEAD read-only like GET and correct the step 6 docs ([28077ba](https://github.com/thevahidal/another/commit/28077ba2a0a24f7c33de9aaebb3381788c7b5f77))
* never commit a stale transaction and send BEGIN with the first query ([496598f](https://github.com/thevahidal/another/commit/496598f2c6241e5371aa0cbab3344231a4a356dc))
* never group a query with one in the other if branch ([5bd98cb](https://github.com/thevahidal/another/commit/5bd98cbe318984e169c90c8c88d8e53d0d339dc7))
* refuse body input nested over 32 levels and document input limits ([9cee54d](https://github.com/thevahidal/another/commit/9cee54da83f96c19b8c206c3fb1e35ceb3d0ffb7))
* refuse changed constants and allow a new type after a return ([617da1a](https://github.com/thevahidal/another/commit/617da1acc542ecc2c3d780ae2b18f2a1ffa66681))
* refuse changed constants and allow a new type after a return ([4846388](https://github.com/thevahidal/another/commit/4846388183a392c0b1cc276371d729ed768a840e))
* refuse or after one, nest SQL comments and allow $ in names ([0646462](https://github.com/thevahidal/another/commit/0646462841be0796f72fcd194b5643390c70f60f))
* treat a count of 0 as missing only for execute ([c1ca763](https://github.com/thevahidal/another/commit/c1ca76392fb6f2804a1df471df19d8c63058fad0))


### Documentation

* deferred constraints stay deferred in tests ([dfa3910](https://github.com/thevahidal/another/commit/dfa3910ab07aad0d08c8a4514a6b5a09b1856383))
* describe execute over a list ([26706b0](https://github.com/thevahidal/another/commit/26706b0b11353c24645561dbff18110aca2f61c3))
* explain the in-process engine ([9a6f337](https://github.com/thevahidal/another/commit/9a6f3370fa59d161eb6284930637d070f538fb39))
* plan the rest of 0.5 and later milestones ([28b6d2a](https://github.com/thevahidal/another/commit/28b6d2afb3d3e2b0ec275bf913096531a1171918))
* update benchmark numbers and drop the Postgres CPU claim ([1a56b4c](https://github.com/thevahidal/another/commit/1a56b4c37471dc762934971165bcb8cf83f4d697))

## [0.4.2](https://github.com/thevahidal/another/compare/v0.4.1...v0.4.2) (2026-12-09)


### Bug Fixes

* say plainly that arithmetic is not supported yet ([3365191](https://github.com/thevahidal/another/commit/3365191a8e4b3f73147b7c59a77d02d0ef74b28d))
* say that arithmetic is not supported yet ([dd58882](https://github.com/thevahidal/another/commit/dd5888211dc348ee762e917b567e8bc3653b6d39))


### Documentation

* simplify the README opening ([93a5142](https://github.com/thevahidal/another/commit/93a5142410f2a4aa3bdd2f310f33ff2b7a701fd7))
* simplify the README opening ([d129e45](https://github.com/thevahidal/another/commit/d129e454f293cc6a0447887347629b6bdf44e9c2))

## [0.4.1](https://github.com/thevahidal/another/compare/v0.4.0...v0.4.1) (2026-12-09)


### Documentation

* add documentation site ([7932f4e](https://github.com/thevahidal/another/commit/7932f4e199bc0c535ed67a5749dc2bcf85edb883))
* add documentation site and lead with the native engine ([4d30e90](https://github.com/thevahidal/another/commit/4d30e90f1338a7c9884721a848bed06c608b154c))
* apply the new logo, headline and accent color ([77fa6f1](https://github.com/thevahidal/another/commit/77fa6f1dc39c8b1667a627f3ca43c18007fc5505))
* drop the badge and say the syntax will change ([eaa5fc6](https://github.com/thevahidal/another/commit/eaa5fc63373dce8c12d759b7b4694a8f25c3af07))
* fix shell comment, Postgres path and Pages setup ([b2ecb55](https://github.com/thevahidal/another/commit/b2ecb55022bb23f52a87fe36f88824049676ab32))
* say the handler syntax will change and trim samples ([7f0cb45](https://github.com/thevahidal/another/commit/7f0cb45cf05d4d2c377c029b7785eccae067bd88))
* shorten the README and lead with the native engine ([b107e46](https://github.com/thevahidal/another/commit/b107e46fb220d816adeba7ed63f89e0466ad17cb))
* start with a database-free tutorial and move Postgres to connectors ([6939995](https://github.com/thevahidal/another/commit/69399955150ba02fc15e4cbcb7e6a8dcf50c8606))
* trim the one-time release setup ([fb2d38e](https://github.com/thevahidal/another/commit/fb2d38e7ed8ccf288cd2afc78ed356955c7f8344))
* use a database-free sample on the landing page ([574c71e](https://github.com/thevahidal/another/commit/574c71e827e5cb604da2760ae78527f8854af11f))

## [0.4.0](https://github.com/thevahidal/another/compare/v0.3.0...v0.4.0) (2026-12-08)


### Features

* add blog example ([0ed66b1](https://github.com/thevahidal/another/commit/0ed66b13b370d71c938a06fb3fb208136d6676a1))
* add native extra that installs the engine ([5a13a00](https://github.com/thevahidal/another/commit/5a13a003a2d03b4c52918bd094522ee482a3ea79))
* add native Rust engine ([b9f5334](https://github.com/thevahidal/another/commit/b9f53342593ccdd79fc7176e468bdfd657d905ee))
* say what to write instead of unsupported values ([b9de2ea](https://github.com/thevahidal/another/commit/b9de2ea2f72a423eedc2355bc27f03b381a5218c))


### Bug Fixes

* keep untyped extra arguments working and reject custom body classes ([66a1e1c](https://github.com/thevahidal/another/commit/66a1e1c438dde26d2e162c2055e3d4ce59e1746d))


### Documentation

* add agent native goals ([3ba81da](https://github.com/thevahidal/another/commit/3ba81da3d08114b0d35859f0aa3686477c4ef527))
* cover the native engine in the README ([381efdb](https://github.com/thevahidal/another/commit/381efdb17cb23ddd1c71573bd177389c82190dd2))
* define milestones up to 1.0 ([7e2ef63](https://github.com/thevahidal/another/commit/7e2ef632db8077036904a91edbde2fc50f8028f7))
* explain releasing ([8b82004](https://github.com/thevahidal/another/commit/8b82004cb136c1eb2e50c5b533269e43d97baa95))
* plan built-in database and replication ([4e6cb32](https://github.com/thevahidal/another/commit/4e6cb326dfe81b9bea37d7fb9b69ca3f057e8ca6))
* plan type safety step ([5079672](https://github.com/thevahidal/another/commit/507967200e4223293f188cb657edbed8a53e7871))
* start with an example that runs on both servers ([19d312a](https://github.com/thevahidal/another/commit/19d312a3368732e7f60e42cb24d2d7211acaddba))
