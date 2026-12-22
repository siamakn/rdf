# NOMAD Training Resources

This is a lightweight, static web application to explore and filter NOMAD training resources using RDF/JSON-LD metadata. It supports dynamic filtering, structured metadata display, and is deployable via GitHub Pages.

### To add or update resources:

1. Place your update or new JSON-LD files in `data/`.
2. Run:

```bash
python convert.py
python generate_filelist.py
```

### NOMAD archive files

`oasis_archives/` holds the 173 `*.archive.json` files that are on the FAIRmat Oasis (checked on 22 December 2026).

To make archive files from the JSON-LD files, run `convert.py` first and then:

```bash
python jsonld_to_nomad_archives.py RDF
```

The new files go into `nomad_archives/`. Empty that folder before you run the script again, because it never overwrites files.

The descriptions and dates of the 16 `(YouTubePlaylist)` files were edited on the Oasis and are not in the JSON-LD files. Keep the versions in `oasis_archives/`, and do not replace them with the script's output.
