# Stock Trigger Desk

Every weekday at about 6:47 pm IST this checks NSE and BSE companies above ₹5,000 crore, applies your fundamental filter, looks for technical triggers on the stocks that pass, and emails you new ones. It also updates a dashboard where you can change every rule.

## Set up (once)

1. **Create a GitHub account**, then a new **public** repository called `stock-alerts`.
   Free GitHub accounts can host the dashboard only from a public repository. Your rules, alert log and dashboard will be visible to anyone with the link. Your email address and password stay private in step 4.
2. **Upload the files.** Unzip this folder, open the repository, choose *Add file > Upload files*, drag in everything inside the folder and commit.
   A run may start by itself and fail at this point because the email is not set up yet. Ignore it.
   Check that `.github/workflows/daily.yml` appears. On a Mac, press Cmd+Shift+. to see the hidden `.github` folder. If it is still missing, choose *Add file > Create new file*, type `.github/workflows/daily.yml` as the name and paste in the file's contents.
3. **Create a Gmail app password** at https://myaccount.google.com/apppasswords (2-Step Verification must be on). This is a separate 16-letter password, not your normal one.
4. **Add three secrets** in *Settings > Secrets and variables > Actions > New repository secret*:

   | Name | Value |
   |---|---|
   | `EMAIL_USER` | the Gmail address that sends the alerts |
   | `EMAIL_APP_PASSWORD` | the app password from step 3 |
   | `EMAIL_TO` | the address that receives the alerts |

5. **Turn on the dashboard:** *Settings > Pages > Source > GitHub Actions*.
6. **Test the email:** *Actions > Daily stock check > Run workflow*, tick *Only send a test email*, run.
7. **Do the first real run:** the same button without the tick. The first run is slow because it loads accounts for every company. If Yahoo limits access, the rest load over the next few days.

The dashboard address is `https://YOUR-USERNAME.github.io/stock-alerts/`.

## Change the rules

Edit any rule on the dashboard and the results change at once. To use the new rules for emails, press **Save for email alerts** and follow the three steps shown. The file it changes is `config/criteria.json`.

## How each figure is worked out

| Figure | Definition |
|---|---|
| Growth, latest year | Latest annual accounts against the year before |
| 3-year CAGR | Compound growth over the last three years (needs four years of accounts) |
| 3-year simple average | Average of the three yearly growth rates |
| ROE | Net profit ÷ average of opening and closing equity |
| ROCE | EBIT ÷ (total assets − current liabilities), at year end |
| P/E | Yahoo's trailing P/E; if absent, market cap ÷ latest annual profit |
| PEG | P/E ÷ 3-year profit CAGR. Blank when profit has shrunk |
| DMA | Simple average of closing prices, adjusted for splits and bonuses but not dividends |
| RSI | Wilder's method |

| Latest quarter growth | Latest quarter against the same quarter a year earlier. A quarter older than 200 days is ignored |
| Operating cash flow to net profit | Total for the last three years, as a percentage |
| Promoter shares pledged | Percentage of the promoters' own holding, from the NSE filing |

- Quarterly, cash flow and pledge figures load for the most promising companies first, and for the rest over several runs.
- For those figures a rule can say *keep it, with a warning* when there is none. The alert then lists what could not be checked.
- Otherwise a missing figure never counts as a pass. Those stocks are under **Missing data**.
- Growth from a loss or zero is left blank because the percentage has no meaning.
- Annual accounts are re-read weekly. Market cap, P/E and prices are read every run.

## When an alert is sent

A stock must meet **every** fundamental rule that is switched on. After that, **any one** technical trigger or FII/DII rule is enough. They do not have to happen together.

## Volume surge

Average daily volume of the last 5 sessions is compared with the average of the 90 sessions before them. The trigger fires on the day it first reaches 5 times, and only if the price is higher than 5 sessions ago. Every share bought is also sold, so volume alone cannot show buying; the price condition is what points to buying pressure. All four settings can be changed.

## FII and DII buying (optional signal)

- The stakes come from each company's quarterly shareholding filing on NSE: *Institutions (Foreign)* for FII and *Institutions (Domestic)* for DII. DII includes mutual funds, insurers, banks and pension funds.
- The change is in percentage points of the company's shares, latest quarter less the quarter before. A move from 17.87% to 18.96% is +1.09 points.
- It is never required. It sends an alert of its own, once per stock and quarter, for stocks that pass the fundamental filter.
- Companies file within 21 days of the quarter end, so new figures arrive mostly in January, April, July and October. There is no monthly figure for FII and DII together.
- A stake can also change through a new share issue, a buyback or reclassification, not only by buying in the market.
- Companies that file only on BSE have no figures here. A filing whose totals do not add up is ignored.

## Company news

- Announcements are read from NSE each evening. NSE's own category is used first (*Commencement of commercial production*, *Capacity addition*, *Bagging of orders*, *Postponement*), then the wording.
- For stocks that pass the filter, the attached PDF is opened to look for an amount or capacity. The email quotes the words it relied on and links to the filing, so check it there.
- An order counts when it is at least 10% of the last year's sales. If its size cannot be read, the alert is still sent and says so.
- Announcements up to 7 days old can trigger an alert, once each.
- Capital work-in-progress triggers when it is up at least 50% on a year ago (six months ago if that is missing) and is at least 10% of fixed assets. Balance sheets come twice a year.
- A new plant takes time to fill, so none of this promises higher revenue.

## Extra facts in the email

- Returns are price changes over calendar months, without dividends, beside the Nifty 50 for the same dates.
- The latest quarter is compared with the same quarter a year earlier. Yahoo sometimes lacks the year-ago figure, and the email then says so.
- Pledged shares are a percentage of the promoters' own holding, from the NSE shareholding filing.
- The results date comes from NSE once the company announces it. Until then the email shows the last date allowed: 45 days after the quarter, or 60 after the March year end.

## Company descriptions

Industry, sector and the short description come from Yahoo Finance. They are read once for each stock that passes the filter and renewed about every six months.

## Correct a wrong figure

Add a line to `data/overrides.csv`, for example `TCS,roce,64.2,FY26 annual report`. The metric names are at the top of `screener/engine.py`. A corrected stock is marked **check** on the dashboard. Remove the line when newer accounts are out.

## Controls

- A backup run starts at about 10:17 pm IST. It does nothing if the evening check has already worked.
- If Yahoo refuses the company list, the last saved list (up to a week old) is used with the latest prices, and the dashboard says so.
- An email is sent if the check fails, so silence is not mistaken for "no matches".
- An alert is logged only after its email has been sent. A failed email is retried at the next run.
- If a run is missed, the next one covers the sessions in between. Nothing is sent twice.
- `data/alerts_log.csv` keeps the figures behind every alert.
- If GitHub does not start a run at all, no failure email can be sent. Look at the date on the dashboard now and then.

## Limits

- Shareholding figures come from NSE's website, which can change or refuse automated requests.
- Prices and accounts come from Yahoo Finance through the unofficial `yfinance` library, for personal use. It can be wrong, late or unavailable, and Yahoo can change it without notice.
- Alerts are based on closing prices, not live ones.
- This is a screening tool, not investment advice.

## For developers

`python -m unittest discover tests` runs the tests. `python demo.py` builds `site/demo.html` from invented companies.
