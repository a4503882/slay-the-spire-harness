# Vendored CommunicationMod provenance

- upstream: `https://github.com/ForgottenArbiter/CommunicationMod.git`
- upstream commit: `5e417eb189530986b9047a3c9426889fb261d146`
- upstream branch at import: `master`
- current Harness bridge version: `1.2.1-sts-harness.4`
- H1-A accepted bridge version: `1.2.1-sts-harness.1`

The top-level repository tracks this directory as vendored source, not as a Git
submodule. The H1-A bridge patch modified these six upstream files:

- `pom.xml`
- `src/main/java/communicationmod/CommunicationMod.java`
- `src/main/java/communicationmod/DataReader.java`
- `src/main/java/communicationmod/DataWriter.java`
- `src/main/java/communicationmod/GameStateConverter.java`
- `src/main/resources/ModTheSpire.json`

H1-B additionally modifies or adds:

- `src/main/java/communicationmod/ChoiceScreenUtils.java`
- `src/main/java/communicationmod/GameStateConverter.java`
- `src/main/java/communicationmod/GameStateListener.java`
- `src/main/java/communicationmod/patches/HarnessDisableSteamIntegrationPatch.java`
- `pom.xml` and `src/main/resources/ModTheSpire.json` for the H1-B version

The post-review `.3` patch additively exports the native current map node from
every stable in-run state. This lets the sidecar prove the selected map target
after the map screen closes instead of accepting a generic room change.

The additive burning-elite fix exports the visible `MapRoomNode.hasEmeraldKey`
marker as `has_emerald_key` for the map, current node, and reachable choices.
The player-visible projection preserves only boolean values and leaves the field
absent for older bridges that do not report it. It does not export the elite's
unrevealed encounter or buff. Rebuilding this Java bridge requires a game restart
before the running game can report the new field.

The targeted-play parity fix modifies `CommandExecutor.executePlayCommand` to
match the pinned game's `AbstractPlayer.playCard`: under `Surrounded`, an ENEMY
or SELF_AND_ENEMY card turns the player toward the selected monster before the
card is queued. Untargeted cards and rejected commands leave facing unchanged.
The game's own back-attack calculation and powers remain responsible for damage;
the bridge does not adjust damage, HP, or saves. An offline Java regression runs
the production command method against lightweight state stubs, checking facing
at queue insertion and rejection behavior. Live verification requires restarting
the game with the rebuilt bridge and checking target/facing intent readback.

The original nested `.git` metadata was moved, without deletion, to the ignored
local path `.tools/vendor-git/CommunicationMod.git` when the top-level private
repository was initialized. It can be used with explicit `--git-dir` and
`--work-tree` arguments for upstream archaeology without turning the vendored
directory back into an accidental gitlink.
