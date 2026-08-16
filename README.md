# RigBridge

Animate Roblox characters in Blender, with Claude driving the rig and you taking
over whenever you want to.

It is two halves:

- a **Blender add-on** that opens a small local socket and does the actual work
  inside Blender
- an **MCP server** that Claude Code talks to, which forwards to that socket

Claude can build or read a rig, pose it, key it, **look at what it made** through
rendered previews, and hand the result back to Roblox as a `KeyframeSequence`.
Everything lands as ordinary Blender keyframes on ordinary bones, so you can grab
the timeline at any point and edit by hand — then ask Claude to read your changes
back with `get_controls` and carry on from there.

---

## Setup

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
```

That copies the add-on into every Blender version it finds under
`%APPDATA%\Blender Foundation\Blender\` and registers the MCP server in
`~/.claude.json`. Then:

```
start.cmd
start.cmd "C:\path\to\your_rig.blend"
```

which launches Blender with the add-on enabled and already listening. Restart
Claude Code and run `/mcp` — `rigbridge` should be connected.

To stop: close Blender, or run `stop.cmd`.

The sidebar tab (press <kbd>N</kbd> in the 3D viewport, "RigBridge") shows
whether it is listening and the last few commands Claude ran, so you can see what
it is doing.

### Blender version

Blend files are **not forward compatible** — a file saved in Blender 5.x cannot
be opened by 4.1, it just errors with "not a blend file". `start.cmd` picks the
newest install it can find. The add-on itself works on 4.1 through 5.2: it
handles both the old flat `action.fcurves` and the slotted actions introduced in
4.4, and both shapes Blender uses for matrix custom properties.

Blender 5.2 here lives at `%USERPROFILE%\Blender52\` rather than Program Files,
because it was unpacked from the MSI (`msiexec /a`) — installing properly needs
admin rights. It runs fine from there. If you ever want it in Program Files,
double-click `blender-5.2.0-windows-x64.msi` and accept the UAC prompt.

---

## The two-armature thing

Most good Roblox rigs are **two armatures**, and this trips people up:

| armature | what it is | what you do with it |
|---|---|---|
| control rig (`Armature`, `Rig`, …) | FK bones and IK targets | **pose this one** |
| export rig (`__Rig`) | Roblox joints, driven from the controls by constraints | animation is **baked out of** this one |

Writing to the export rig's bones directly does nothing — the constraint stack
recomputes them on the next depsgraph update and your pose disappears. RigBridge
detects this and refuses with a message pointing at the control rig, rather than
letting the pose silently vanish.

So:

- **`set_controls`** to author a pose (control rig, plain Blender bone-local terms)
- **`get_pose`** / **`export_animation`** to read and bake (export rig, Roblox terms)

`list_rigs` tells you which is which in any given file.

If a rig has no separate controls, both point at the same armature and you can
use `set_pose` directly with Roblox joint rotations.

---

## Getting a rig in

Three ways, best first:

1. **Use your own.** Open any `.blend` with a Roblox rig in it. If the rig came
   from Den_S's *Rbx Animations* exporter it already carries the metadata
   RigBridge needs (`__RigMeta`, and `transform` / `transform1` /
   `nicetransform` on each bone) and everything works immediately.
2. **Match a real character.** Run `dump_rig_script` to get a Luau snippet, run
   that in Studio with your character selected, and feed the printed JSON to
   `build_rig_from_parts`. The rig then has your character's exact proportions.
3. **Stock rig.** `build_rig(rig_type="R15")` builds a standard R6 or R15 rig
   from the tables in `rigspec.py`. Convenient, but stock proportions.

---

## Getting the animation out

`export_animation` gives you three formats:

- **`luau`** — a script that builds the `KeyframeSequence`. Paired with the
  Roblox Studio MCP, Claude can run it straight into Studio with no copy-paste.
  This is the good path.
- **`payload`** — base64 for Den_S's *Rbx Animations* Studio plugin, if that is
  the workflow you already have.
- **`rbxmx`** — a `KeyframeSequence` file; pass `save_path` to write it out and
  drag it into Studio.

Export **bakes**, walking the timeline frame by frame, so constraints, IK and
drivers are all evaluated. What the viewport shows is what you get.

### Rigid limbs, and why the export warns you

A Roblox limb is **one rigid part**. R6 has no elbow and no knee; R15 splits the
limb but each segment is still rigid. An IK control rig will happily bend the
middle of a limb, and that bend is not something a Motor6D rotation can express
— so it bakes out as the part **sliding off its joint**. The numbers look fine,
the Blender viewport looks fine, and the limb looks detached in game.

`export_animation` therefore reports `joint_slide_studs`: how far each joint
translates from its rest socket. Rest is under `0.02`. A deliberate torso bob
lands around `0.1–0.2` and is fine — the torso is exempt, since carrying the
body's rise and fall is its job. Past `0.3` on a limb you get a warning.

The fix is to keep the limb at its **full rest length**: place the IK target on
the arc (the sphere of radius = limb length) about the shoulder or hip, instead
of compensating vertically. Concretely, for a crouch or a breathing idle:

- dropping the hips with the feet **riding along** costs nothing — the legs stay
  rigid and the whole body just moves
- **planting** the feet while the hips drop is what bends the knee, and it cost
  ~0.44 studs of slide per 0.10 of drop on a real R6 IK rig
- torso **yaw** costs a little too, because the IK foot targets usually hang off
  the master control rather than the torso, so the hips rotate out from under them

Measured on the first real animation through this add-on: a planted-feet crouch
drove one leg joint to **1.13 studs** of slide. Re-solving the feet onto the arc
brought the same pose down to **0.15**.

---

## Publishing to Roblox

`publish_animation` bakes whatever is posed in Blender and uploads it to Roblox
as a real `Animation` asset through Open Cloud, handing back an id you can drop
straight into the game. No export, no Studio import, no drag-and-drop.

```
publish_animation(name="Dash_Left", priority="Movement", looped=false)
  -> Published Dash_Left to Roblox as asset 1234567890.
```

`publish_file` does the same for `.rbxmx` files you exported in an earlier
session, and does not need Blender open at all. There is a CLI for it too:

```powershell
python server/publish.py exports/Dash_*.rbxmx
python server/publish.py --dry-run exports/Dash_Left.rbxmx
```

### Credentials

Publishing needs an Open Cloud API key. Create
`%USERPROFILE%\.rigbridge\publish.json`:

```json
{
  "apiKey": "<your Open Cloud key>",
  "userId": 123456789
}
```

Use `groupId` instead if the game is group-owned. The key comes from
create.roblox.com → Settings → Open Cloud API Keys, needs the **`asset:write`**
permission, and its owner must match the `userId`/`groupId` above. The
`ROBLOX_OPEN_CLOUD_KEY` environment variable overrides the file.

The file lives outside the repo on purpose — it is an account credential. The
key is read in the MCP server process and passed straight to the request; it is
never logged, echoed into a result, or written to the manifest. Publishing runs
in the MCP server rather than the add-on for the same reason, and because an
HTTP round trip on Blender's main thread would freeze the viewport until Roblox
answered.

### Publishing is one-way

Roblox can **create** an animation asset but never **update** one. Every publish
mints a new `assetId` and the old one stays on the account forever. Two things
follow:

- **Use `dry_run` while iterating.** It bakes, writes the `.rbxmx` and checks
  your credentials without uploading, so you are not littering the account with
  throwaway assets you cannot delete.
- **The game has to be repointed** after each publish. Anything still holding
  the old id keeps playing the old animation.

Because Roblox itself tracks none of this, `exports/published.json` does:
current id per animation, when it went up, and the chain of ids it superseded.
`list_published` reads it back.

`publish_animation` also **refuses if the slide check fails**, since that would
make a visibly broken animation permanent. It bakes the file anyway so you can
look at it, and `force=true` overrides once you have.

> One caveat worth knowing: Roblox's own docs warn that `.rbxm`/`.rbxmx` files
> "edited outside of Roblox Studio might not upload or function" — and RigBridge
> writes its XML by hand. Confirm a published animation actually plays in game
> before trusting the path for a batch.

---

## Previews

`render_preview` returns actual PNGs, which is what makes this more than a
blind API. Claude should look after posing — numbers alone will not tell you an
elbow is bending backwards.

The renders are set up to be readable rather than pretty:

- the `HumanoidRootPart` is hidden (it is invisible in Roblox and otherwise
  swallows the whole silhouette)
- limbs are colour-coded — left cool, right warm, arms and legs distinct
- a ground plane, because foot placement means nothing without a floor
- everything else in the scene is hidden, so props and Blender's default cube
  stay out of shot (`isolate_rig=false` to turn that off)

Camera angles: `front`, `back`, `left`, `right`, `three_quarter`,
`three_quarter_right`, `top`. A Roblox character faces its `LookVector`,
`(0,0,-1)`, which after the Y-up → Z-up conversion is Blender `+Y` — so `front`
really is the face.

Previews are drawn with flat per-part colours, which is what makes limbs easy to
tell apart. The cost is that a blocky character is symmetrical and gives away
nothing about which way it is facing — the face texture is the only thing that
does, and flat shading does not draw it. Pass **`textured=true`** when you need
to confirm front from back on an unfamiliar rig.

---

## Tools

| tool | what it does |
|---|---|
| `blender_status` | connection + scene state. Call first. |
| `list_rigs` | which armatures exist and what each is for |
| `rig_info` | bone hierarchy, posable joints, keyframes |
| `get_controls` / `set_controls` | read and pose the control rig |
| `get_pose` / `set_pose` | read and pose Roblox joints directly |
| `clear_pose`, `copy_pose`, `mirror_pose` | pose editing; mirror is half a walk cycle for free |
| `set_timeline`, `set_frame` | frame range and fps |
| `list_keyframes`, `delete_keyframes`, `set_interpolation` | timeline editing |
| `render_preview` | see it |
| `export_animation` | bake to Luau / payload / rbxmx |
| `publish_animation` | bake and upload to Roblox, returns the assetId |
| `publish_file` | upload already-exported `.rbxmx` files, no Blender needed |
| `publish_status` | re-check an upload that was still processing |
| `list_published` | current assetId per animation, and what it superseded |
| `build_rig`, `build_rig_from_parts`, `dump_rig_script` | rig creation |
| `run_python` | escape hatch inside Blender |
| `save_file` | save the .blend |

---

## Layout

```
addon/rigbridge/     the Blender add-on
  rigspec.py         R6/R15 tables + CFrame maths (no bpy, so it is testable standalone)
  rbxmath.py         Roblox CFrame <-> Blender matrix, Euler conversions
  rig.py             rig building, pose read/write, control rigs, keyframes
  export.py          baking to Luau / payload / rbxmx
  preview.py         viewport renders
  handlers.py        the command table
  server.py          socket server + main-thread dispatch
server/rigbridge_mcp.py   MCP stdio server (no dependencies)
server/publish.py         Open Cloud upload, manifest, and the publish CLI
tests/               see below
```

### Tests

```powershell
python tests/test_rigspec.py        # rig tables, no Blender needed
python tests/test_mcp_protocol.py   # MCP handshake, no Blender needed
python tests/test_publish.py        # Open Cloud request shape, no network needed
python tests/smoke_test.py          # full loop, needs Blender running
python tests/diagnose_rig.py        # part placement vs spec, needs Blender running
```

`test_rigspec.py` checks the invariant that makes a rig valid —
`Part1.CFrame == Part0.CFrame * C0 * C1:Inverse()` — for every joint, so a typo
in the tables fails loudly instead of producing a subtly bent character.

---

## Rotation signs

Getting a sign backwards produces a plausible-looking pose with the arm folded
across the chest, so it is worth stating. For R15, rotating about **Z**:

| joint | positive Z | negative Z |
|---|---|---|
| `RightUpperArm` | arm out to the character's right | across the chest |
| `LeftUpperArm` | across the chest | arm out to the character's left |

So a right-handed wave is `RightUpperArm: {rot: [0, 0, 115]}`, and `mirror_pose`
turns that into `[0, 0, -115]` on the left. X is the forward/back swing you want
for a walk cycle; Y twists the limb along its own length.

---

## Notes and gotchas

- **The rig has to be in Pose mode.** Posing an armature that is not in Pose
  mode does not reliably take. `set_pose` and `set_controls` force it — they
  make the armature active and switch modes first, and leave it in Pose mode so
  you can carry on by hand.
- **`bpy.ops.render.opengl` ignores `hide_render`.** It draws through the
  viewport pipeline, so hiding something from previews means setting
  `hide_viewport`. Setting only `hide_render` silently does nothing, which is
  how Blender's default cube ends up standing in the middle of every preview.
  `preview._set_hidden()` sets both.
- **The bpy API is not thread safe.** The socket thread never touches it; it
  parks jobs on a queue that a `bpy.app.timers` callback drains on the main
  thread. Do not "simplify" this.
- **Add-ons do not hot-reload.** After editing anything under `addon/`, re-run
  `install.ps1` and restart Blender.
- **Poses are written parents-first**, with a depsgraph update between each bone,
  because a child's placement is computed from where its parent ended up.
- **The export rig must have an identity object transform.** Roblox poses are
  relative to the armature; RigBridge checks and says so rather than exporting
  something skewed.
- Rotations in `set_pose` are relative to the rig's **rest pose**, matching
  Roblox's `Motor6D.Transform` / `Pose.CFrame`. Zero means unchanged.
- Rotations in `set_controls` are plain Blender bone-local degrees in the bone's
  own rotation order — a different thing. `get_controls` reports the mode.
- **An unkeyed pose does not survive a frame change.** `insert_keyframe=false`
  writes the bone, but if that bone already has keyframes the action overwrites
  it on the next depsgraph evaluation — and `render_preview` and
  `export_animation` both cause one. So the pose applies, reports success, and
  is gone by the time you look at it. `set_controls`, `set_pose` and `clear_pose`
  now return a `warning` when they spot this. Keep `insert_keyframe` on unless
  you genuinely want a throwaway pose.
- **`clear_pose` follows the pose to wherever it lives.** On an IK file every
  export-rig joint is constraint-driven, so clearing the export rig would be
  discarded; it clears the control rig instead, matching where `set_controls`
  writes. Pass `armature` if a file has more than one control rig.
- **Bone-local axes are per-bone and worth measuring, not guessing.** On a real
  imported IK rig the arms came out asymmetric: `+X` was outward for *both*
  arms, while the forward swing was `+Z` on the right arm and `−Z` on the left.
  The cheapest way to find out is to rotate one axis on one bone, then read the
  world-space delta of the bone's tail — a single `run_python` call settles what
  several renders will not.
- **Measure the visible part, not the bone tail.** The bone tail lies *on* the
  bone's own roll axis, so rotating about it reads as zero movement — but the
  limb mesh hangs off that axis and does swing. On the R6 IK rig the export
  rig's `Left Arm` / `Right Arm` follow the control bones **`LeftArm.002` /
  `RightArm.002`** (legs follow `Bone.001_L.002` / `Bone.001_R.002`), so those
  are what to measure. Take the mesh's **local axis of greatest extent** and
  push it through `matrix_world` — a Roblox limb is a 1×2×1 box, and a naive
  longest-corner-to-corner search returns the *body diagonal* instead of the
  long axis.
- **`preview`'s `front` camera sits at `+Y`, so the character faces `+Y`.** Get
  this backwards and every forward/back sign inverts, which looks exactly like
  a mis-measured rig. Confirm it before trusting a sign.
- **Drive each arm from `UpperArm` alone and leave `Arm.002` at zero.** The
  `CHILD_OF` inverse cancels `Arm.002`'s 45° rest offset, so zero there means
  "arm in its default pose" and the visible rotation is just `UpperArm`'s
  delta. Rotating *both* bones compounds two rotations and is very hard to aim.
  It also keeps the arm pinned to its socket: a whole idle came out at
  0.016–0.025 studs of arm slide this way.
- **Arm angles read from straight down, not from the T-pose** — `0` is the arm
  hanging at the side. `+X` abducts outward (both arms), forward is `+Z` right /
  `−Z` left, and `Y` is twist. Note these compose in XYZ euler order, so a large
  `X` rotates the axis a later `Z` swings about: `X=-50, Z=-55` does *not* give
  "down 50 and forward 55", it folds the arm across the chest. Set the big
  swing on one axis and keep the other small, then verify the resulting world
  direction numerically.
- In `run_python`, `rig`, `export`, `preview`, `rigspec` and `rbxmath` are both
  pre-bound names and importable (`import rig` works) for the duration of the call.
