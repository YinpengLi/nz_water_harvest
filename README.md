# NZ Water Harvest 

## Overview

This code will take source urls and will download files, produce a manifest and summary csv, and produce a digest yaml file.

## Folder layout

nz_water_harvest/
│
├───data
│   ├───extracted
│   │   ├───links #extracted links from html pages
│   │   └───text #extracted text from pdfs
│   ├───processed
│   └───raw
│       ├───dataset #dataset files
│       └───literature #literature files
├───logs #contains summary.csv
├───outputs #contains manifest.csv
│   └───digests #yaml file digests
└───sources #contains sources.csv

## Workflow
1. Copy URLs into sources.csv
2. Run run.py

### Install requirements

```bash
pip install -r requirements.txt
```