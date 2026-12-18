# vxc-car-search
Vehicle Exchange Colorado - search approved dealerships for available vehicles to do VXC

## Usage
`python main.py` performs three steps:
1. Syncs the official VXC Participating Dealerships Google Sheet into `dealerships.json` (caching all active Colorado dealerships and preserving learned phone numbers, platforms, and `requests`/`selenium` fetch methods).
2. Starts the pure HTML/CSS web viewer immediately at `http://127.0.0.1:5000`.
3. Scrapes EV/PHEV inventory in the background (defaulting to Colorado Springs) and saves listings to `vehicles.json`.

### CLI Options
```bash
python main.py                          # Sync dealers, start web viewer on :5000, scrape Colorado Springs in background
python main.py --serve-only             # Start web viewer immediately using cached JSON files
python main.py --update-only            # Sync dealers and scrape Colorado Springs synchronously, then exit
python main.py --sync-dealers-only      # Update dealerships.json from the VXC Google Sheet and exit
python main.py --city Denver            # Scrape a different Colorado city
python main.py --all                    # Scrape all eligible Colorado dealerships statewide
python main.py --dealer fordmotorcity   # Scrape specific dealership(s) by ID/name/domain substring
python main.py --port 5000              # Customize HTTP server port
```

## Screenshots

## Install
```
python -m venv pyenv
source pyenv/bin/activate
pip install -r requirements.txt
python main.py
```
open browser to localhost:5000

## Sources
VXC Info
https://energyoffice.colorado.gov/vehicle-exchange-colorado

CO Rules
https://www.coloradosos.gov/CCR/GenerateRulePdf.do?ruleVersionId=12196&fileName=1%20CCR%20201-5

Locations for Participating Dealerships
https://drive.google.com/file/d/1G-nzeJoPgiBLMnGAeZNzFGHpmBbSRfVzNkSfIdHf8dg/view

DMV Private Sales
https://dmv.colorado.gov/buying-and-selling

Sales and Use Tax
https://tax.colorado.gov/sales-use-tax-topics-motor-vehicle-sales

CO Bill of Sale
https://dmv.colorado.gov/sites/default/files/2026-10/DR%202173.pdf

CO Title
https://dmv.colorado.gov/title

Toyota How To Trade
https://www.westernslopetoyota.com/how-to-trade-in-car-process/

Toyota Sell or Trade
https://www.mountainstatestoyota.com/sell-my-car.htm

Phil Long EV
https://www.phillong.com/ev-near-me.htm

Ford VXC
https://www.loveford.com/vehicle-exchange-colorado-vxc-loveland-co

RH Autobroker
https://www.rhautobrokers.com/
