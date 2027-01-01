# Installing and updating on Home Assistant

Recipe Library is installed from this GitHub repository, which is a Home Assistant app repository.
Home Assistant downloads a ready-made image; nothing is built on your device and no files are copied by hand.

## First installation

1. Take a full Home Assistant backup.
2. In Home Assistant open **Settings → Apps**.
3. Add this repository using its address:
   `https://github.com/pheufr/ha-raven-house-recipies`
4. Refresh the app repository.
5. Select **Recipe Library** and install it. This downloads the pre-built image, so the device needs
   internet access.
6. Start the app and open its Web UI.
7. Optionally turn on **Show in sidebar**.

To use AI-assisted import, see "Setting it up" in the app's Documentation tab
([`recipe_library/DOCS.md`](../recipe_library/DOCS.md)).

## Updating

1. Refresh the Recipe Library repository in Home Assistant.
2. When a new version is shown, select **Update**.

Your recipes, meal plans, shopping lists, photos, settings and the stored OpenAI key are in the
app's `/data` storage, which Home Assistant keeps across updates, restarts and reinstalls of the
image. Take a Home Assistant backup before a major release (a change in the first number of the
version).

Do not expose the app's port or port-forward to it. Use your existing secure Home Assistant remote access.

## What has and has not been verified

Checked in GitHub Actions on every change: the image builds for both `aarch64` and `amd64`, the
container starts, answers its health check, refuses connections that do not come from Home
Assistant, and keeps its data when the container is replaced. The `aarch64` check runs under
emulation.

**Not yet verified on a real Home Assistant Green:** installing from the repository, Ingress, the
AppArmor profile (`recipe_library/apparmor.txt`), recognising Home Assistant administrators (the
app has only been tested against stand-ins for Supervisor), and updating from one published
version to the next. Until someone has done that, treat `aarch64` support and AppArmor compatibility as expected
but unproven. If the app does not start, look for AppArmor denials in the Supervisor and host logs first.

Checklist for that first run on the device:

- [ ] The repository can be added and Recipe Library appears after a refresh.
- [ ] It installs without building anything locally.
- [ ] It starts, and the Web UI opens through Ingress, also from the mobile app and remotely.
- [ ] No AppArmor denials are logged while creating, editing and importing recipes.
- [ ] A Home Assistant administrator sees **Administration** in the app's menu; another household
      user does not. The app's log has no warning about the Supervisor version.
- [ ] After a restart, and after an update to a newer version, everything is still there.

## Development builds

Developers can build and run the app locally; see "Develop" in the [README](../README.md) and
[`RELEASING.md`](RELEASING.md). Local builds and `scripts/package_ha_app.py` are for development
and debugging only. Published images are built by GitHub Actions.
