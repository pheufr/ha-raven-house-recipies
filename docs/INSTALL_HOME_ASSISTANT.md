# Home Assistant Green installation notes

1. Take a full Home Assistant backup.
2. Install Samba share or Studio Code Server to access files.
3. Copy the contents of `ha_app/recipe_library/` into `local_apps/recipe_library/` so `config.yaml` is directly inside that folder.
4. Open Settings → Apps → Install app. Reload/check the local app repository if needed.
5. Install Recipe Library, start it and open its Web UI.
6. Optionally enable Show in sidebar.
7. Test create/edit, restart persistence, second-user attribution, mobile access over the existing Home Assistant remote URL, and ZIP export.

The app's `/data` is persistent and managed by Supervisor. Do not expose the app port directly or port-forward it. Use the existing secure Home Assistant remote access method. A GitHub source update does not automatically update a locally copied app; document a release/build update process.
