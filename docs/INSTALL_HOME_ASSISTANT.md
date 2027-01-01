# Home Assistant Green installation notes

## Build the app folder

Home Assistant builds a local app from the folder that holds its `config.yaml`, so that folder
must contain everything the Dockerfile needs. On a computer with Python 3.12+ and this repository:

```sh
python scripts/package_ha_app.py
```

This writes `dist/recipe_library/`: the files from `ha_app/recipe_library/` plus `app/` with the
application wheel and its hash-locked `requirements.txt`. (`--zip` also writes
`dist/recipe_library-<version>.zip`. Tagging a release `v<version>` on GitHub attaches the same ZIP
to the release.)

## Install

1. Take a full Home Assistant backup.
2. Install Samba share or Studio Code Server to access files.
3. Copy the contents of `dist/recipe_library/` into `local_apps/recipe_library/` so `config.yaml` is directly inside that folder.
4. Open Settings → Apps → Install app. Reload/check the local app repository if needed.
5. Install Recipe Library, start it and open its Web UI. The first install builds the image on the device and needs internet access to download the base image and Python packages.
6. Optionally enable Show in sidebar.
7. Test create/edit, restart persistence, second-user attribution, mobile access over the existing Home Assistant remote URL, and ZIP export.
8. Optional, for AI-assisted import: on the app's Configuration tab add the Home Assistant user names or user IDs of the people who may manage it under Administrators, and restart the app. Those users then see an Administration link in the app, where the OpenAI API key is entered, tested and enabled. The key is stored in the app's `/data`, so Home Assistant backups of the app contain it.

The app's `/data` is persistent and managed by Supervisor. Do not expose the app port directly or port-forward it. Use the existing secure Home Assistant remote access method.

## Update

A GitHub source update does not automatically update a locally copied app. To update:

1. Download the library ZIP from the app's Settings page as a precaution.
2. Get the new source, check that `version` in `ha_app/recipe_library/config.yaml` has increased, and run `python scripts/package_ha_app.py` again.
3. Replace the contents of `local_apps/recipe_library/` with the new `dist/recipe_library/`.
4. Reload the app store so Home Assistant notices the new version, then update (or rebuild) the app from its page.

The library in `/data` is kept across updates and rebuilds.

## Not yet verified

This version has been built and run as a container on amd64 only. Before relying on it, check on
the device itself: that the image builds for aarch64, that the app starts under the shipped
AppArmor profile (`apparmor.txt`), and the tests in step 7 through real Ingress. If the app does
not start, look for AppArmor denials in the Supervisor and host logs first.

AI-assisted import makes outbound connections (to OpenAI and to web pages being imported). It has
been tested against stand-ins, not the real OpenAI API and not from inside Home Assistant. After
adding a key, use Test connection; a network failure there may also be an AppArmor denial.
