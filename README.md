# Ledgerly

Each account is limited to one active login session. Signing in again replaces the active session; older sessions are signed out when they make their next request. Apply database migrations after updating the app.

A Django personal finance tracker for accounts, transactions, transfers, monthly budgets, savings goals, recurring items, reminders, reports, backups, and cash-flow projections. Each signed-in user has a separate set of finance records stored in a local SQLite database.

The interface is available in English and Kiswahili. Use the language selector on the sign-in page or in the app header; date and time defaults follow the Kenya locale and Nairobi time zone.

Transactions, budgets, savings goals, reports, and backups each have a dedicated page. The overview focuses on monthly totals, accounts, and upcoming items.

Monetary values are stored in USD as the base currency. Transactions, transfers, recurring items, and planned transactions also retain their entered currency, original amount, and applied rate. Exchange rates are fetched daily from Frankfurter and cached locally; if the service is unavailable, the app uses the last cached rates and then manual fallback rates. Frankfurter currently does not provide KES, so KES uses the configured manual fallback rate. Rates are informational estimates and are not financial advice.

Accounts have an opening balance; transactions can optionally be assigned to an account, and transfers move value between two accounts without affecting income or spending totals. Existing transactions remain intact after migration and are left unassigned until edited or otherwise linked; those records are excluded from account balances and net worth until assigned. Credit card and loan balances display the amount owed. Other asset and investment accounts track manually entered balances; investment holdings and market performance are not synced.

Transactions can be edited, searched, filtered by type and date, and imported or exported as CSV. CSV files use `date,description,amount,kind,category,account,currency (CODE)` columns; imported amounts are converted using the file currency when provided, or the selected display currency otherwise. Categorized expense transactions count toward their matching budgets; income and internal transfers do not. Savings goals can include a target duration and planned monthly contribution. A reminder appears on the Notifications page until the month's planned contribution is met; the plan is informational and does not move money automatically. Goal contributions are recorded as transfers between accounts, so goal progress and balances update without recording the contribution as spending. Reports summarize six months of income and spending. Positive unspent budget amounts roll forward month to month. Recurring items can be recorded as paid to create a transaction and advance their next date; the Notifications page shows due-soon payments, savings-plan reminders, and budget alerts. The overview shows the projected net effect of scheduled items over the next 30 days, and reports include a 12-month forecast incorporating planned and recurring transactions. Daily net-worth snapshots are created when the dashboard is visited. The Backups page offers PDF reports and Excel workbooks for analysis, plus a complete JSON backup that can be restored; restoring replaces the signed-in user’s finance data.

## Run locally

1. (Optional) Create and activate a virtual environment.
2. Install dependencies: `python -m pip install -r requirements.txt`
3. Create the database tables: `python manage.py migrate`
4. Start the development server: `python manage.py runserver`
5. Open `http://127.0.0.1:8000/` and create an account.

Run checks with `python manage.py check` and the test suite with `python manage.py test`.

The first registered user claims any existing finance records with no owner; later users see only their own records. The app does not connect to banks, so balances and transactions require manual entry or CSV import. Configure `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, and HTTPS cookie/proxy settings before production deployment. JSON backups contain personal financial data; store them securely.
