<p align="center"><img src="erp/static/erp/swiftsuite-logo.png" alt="Swiftsuite – Lean ERP Software" width="460"></p>

**Swiftsuite is a lean ERP application for small trading companies.** It covers the daily workflow from order to delivery note, invoice, payment and reporting, in German, English and Vietnamese. AI features are the next major step on the [roadmap](ROADMAP.md).

The project grew out of the real needs of a small German-Vietnamese trading company that buys consumer goods in Germany and sells them to customers in Vietnam.

> **Status (31 December 2026):** working prototype, in active development. A working demo is planned for January 2027.

**[Product presentation (PDF, 12 slides)](docs/swiftsuite-presentation.pdf)** · [Roadmap](ROADMAP.md)

![Home page with the six main tasks](docs/screenshots/home.png)

## Features

| Area | What it does |
|---|---|
| **Products and stock** | Stock is always the sum of all movements, never a field that can be overwritten. Warnings below minimum stock. Two-level categories, product names in three languages. |
| **Orders and deliveries** | Drafts stay editable. One binding release checks stock, books it exactly once and creates the invoice. |
| **Customer-specific procurement** | For goods bought for one particular customer: receipt and issue are booked together, stock stays unchanged. |
| **Documents** | Delivery notes and invoices as A4 print views (PDF via the browser), in the customer's language. Prices, addresses and the EUR/VND rate are locked into the invoice. |
| **Payments** | Assign incoming payments to invoices, partial payments, due dates, overdue invoices. |
| **Customer accounts** | Balance per customer and currency, account statement with Excel download, balance corrections with a mandatory reason. |
| **Reports** | Nine reports with shared filters, charts and Excel download: revenue by product and month, top and flop products, revenue and profit by customer, order frequency, average order value, frequently bought together, customer retention, slow movers, margins and price trends. |
| **Three languages** | Interface language, document language and product texts are independent of each other. |

<table>
<tr>
<td width="50%"><img src="docs/screenshots/products.png" alt="Product list with stock levels"></td>
<td width="50%"><img src="docs/screenshots/delivery.png" alt="Draft delivery before release"></td>
</tr>
<tr>
<td><img src="docs/screenshots/customer-accounts.png" alt="Customer accounts with balances"></td>
<td><img src="docs/screenshots/reports.png" alt="Report overview with key figures"></td>
</tr>
</table>

*All screenshots show fictional demo data.*

## Try it locally

You need Python 3.13. The app runs on your own computer and needs no internet connection once installed.

**Windows (PowerShell)**

```powershell
py -3.13 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

**macOS / Linux**

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

**Then, on every system**

```bash
python manage.py migrate
python manage.py createsuperuser
python manage.py demodaten
python manage.py runserver
```

Open <http://127.0.0.1:8000>, choose your language and sign in. `demodaten` creates a small set of fictional products, customers and an exchange rate.

After the first setup you can start the app by double-clicking `Swiftsuite.bat` (Windows) or `start.command` (macOS).

> **Local use only.** The settings are meant for development (`DEBUG = True`, SQLite). Do not put this version on a public server. Tax details on invoices are placeholders and need expert review before real use.

## Technology

Python, Django, SQLite, openpyxl and Chart.js (bundled). No external services.

| Path | Content |
|---|---|
| `erp/models.py` | Data model |
| `erp/services.py` | Release of a delivery, the only place where a delivery changes stock |
| `erp/konten.py` | Customer accounts |
| `erp/berichte.py`, `erp/verkaeufe.py` | Reports and sales history |
| `erp/views.py`, `erp/templates/` | Interface and documents |
| `erp/tests.py` | Test suite, run with `python manage.py test erp` |
| `locale/` | English and Vietnamese translations |

Code, comments and identifiers are in German, matching the business vocabulary of the original specification.

## How it is built

Development happens in stages. Each stage is planned separately, implemented together with [Claude](https://claude.com), covered by automated tests (currently 132) and approved by the developer. This repository is a published snapshot that is updated after completed stages; day-to-day work takes place in a private repository.

## License

© 2026 alex-brueck. All rights reserved.

The source code is published for viewing. No license to use, modify or distribute it is granted at this time, beyond what GitHub's Terms of Service allow. Please open an issue if you are interested in using Swiftsuite. Chart.js is included under its own [MIT license](erp/static/erp/vendor/chart-LICENSE.md).
