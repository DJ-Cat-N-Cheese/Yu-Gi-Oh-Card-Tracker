# Accounts: several people on one server

Several accounts on one OpenYuGi server, each with its own collections, decks, storages, ledger, imports, scans and
preferences. Card data, pictures, prices and the scanner's models exist once for everybody. Several people signing in
to one shared collection is not what this is for.

## What is whose

**Each account's own** (`data/users/<account id>/`, the same layout as `data/` below it):

| Data | Path | Service |
| --- | --- | --- |
| Collections, storages and their pictures | `collections/`, `collections/storage/` | `persistence`, `storage_service`, `operations` |
| Decks, deck folders, the deck library | `decks/` | `persistence`, `deck_library_service` |
| Ledger: purchases, sales, sealed products, openings | `ledger/`, `purchases/` | `ledger_service` and the services on it |
| Imports in progress | `imports/` | `import_draft_service` |
| Scan session, review, own card scans | `scans/`, `scan_frames/` | `scan_session`, `review_desk`, `card_scans` |
| Preferences | `preferences.json`, `ui_state.json` | `preferences` |
| Value of each collection per day | `prices/collection_totals.json` | `collection_values` |
| Undo logs and the history of its own changes | `changelogs/`, `audit/` | `changelog_manager`, `audit` |
| Playtest duels | in memory, by account | `playtest_duels` |

**Shared by all**: card databases and the overlay (`db/`), the catalog, card and set pictures, price sources and
series, product links, exchange rates, ban lists, scanner models.

**Administrators only**: server settings (`config.json`), the list of accounts, invitations and registration,
updates and sources, automatic backups of the whole server, the scan lab, and every change that alters what all
accounts see (product links, prices entered by hand, price imports, exchange rates by hand). Reading those stays open.

## How it works

- **Accounts** are kept in `data/users.json` (atomic writes, a lock across processes). An account has an immutable
  random id (128 bits, hex), a unique user name (compared without case), a display name, a role (`admin` or `user`),
  whether it is active, a password hash (scrypt through Werkzeug, as before), when it was made and last signed in.
  Folders are named by the id only: a name can change, and no request ever names a folder.
- **Sessions and API keys** belong to an account. A session ends when its account's name, password, role or state
  changes. A key never has more than its owner's role allows (`user`: up to `write`).
- **Scope and role are two things.** The scope says how strong a credential is over its own account's data. Running
  the server is up to the role: the routes in `SERVER_ADMIN_PREFIXES` and `SERVER_ADMIN_CHANGES` (`src/api/auth.py`)
  need an administrator, whatever the scope. A test makes every route that needs `admin` either a server route or a
  personal one (`PERSONAL_ADMIN_ROUTES`). The role is checked on the path the router matched (`scope["path"]`). The
  route object of an included router only knows its own part of the path.
- **Personal services** are module-level stand-ins (`UserScoped`, `src/core/user_scope.py`). Each call goes to the
  instance of the current account, made when it is first needed and kept in a bounded cache. Code that imports
  `persistence` keeps working. The account comes from the actor that the middleware already sets. Work without a request
  names its account with `acting_as`. Background jobs on personal data (collection values) go through the accounts one
  at a time, each in its own context.
- **The account taken over from a single-user installation keeps `data/`.** Only later accounts get
  `data/users/<id>/`. Nothing of an existing installation moves, so its paths and tests stay valid. Its personal
  backup picks its personal paths out of `data/` (`OWNER_PATHS` in `src/services/personal_backup.py`).
- **The scanner is lent to one account at a time** (`src/services/scan_lending.py`). Its recognition engine exists
  once, because one per account would multiply the models, and two tables' pictures must not be mixed. Every account
  has its own scan session (folder, queue, review, saving). The engine is lent to the account that is reading. It passes
  on after 20 s without pictures, or after 120 s while another account waits. On a change of holder the engine forgets
  the old table and learns the new account's last cards. Pictures of the waiting account stay in its own queue.
- **Deleting an account can be undone** (`src/services/account_deletion.py`). The steps are written to a journal, and
  each one can be done again. The account's folder moves in one rename to `data/users/.deleted/` with its record. An
  administrator can bring it back or remove it for good. An interrupted deletion is finished at the next start. The
  last active administrator, one's own account and the account taken over from the single-user installation cannot
  be deleted.
- **Invitations** are used once, expire and can be revoked. Registration is off unless an administrator opens it, so an
  existing installation never starts offering public sign-up by itself.
- **Backups.** Everybody can download their own data (Settings → Account) and check or restore it. Administrators can
  download any account's data, restore parts of it, and back up all accounts at once. A personal backup never holds
  shared data, credentials or the history.

## Upgrading an existing installation

At the first start of this version (data version 3), the automatic backup `openyugi-before-update-v3-*.zip` of `data/`
and `config.json` is made first. After it:

1. The account in `config.json` becomes the first account, role `admin`, with the same user name and password hash
   (`OPENYUGI_ADMIN_USERNAME` / `OPENYUGI_ADMIN_PASSWORD_HASH` still win, as before).
2. Its data stays where it is. Nothing is moved, copied or rewritten.
3. API keys made before act for this account. Sessions made before end once, so everybody signs in again.
4. Nothing is guessed for other accounts. Everything in `data/` belonged to the one account, and new accounts start
   empty.
5. A second start changes nothing (`users.json` is read, never made again). If `users.json` is damaged, sign-in stops
   with a reason; it never makes a new administrator.

`tests/test_upgrade_to_multi_user.py` covers this.

**Going back** to the version before: stop the server and check out that version. It reads `config.json` (unchanged),
`data/` (unchanged) and `sessions.json` (it ignores the new field). Accounts made after the upgrade, and their data in
`data/users/`, cannot be reached from the older version. They are not deleted. Download their personal backups
before going back.

## When no administrator can sign in

Anyone who can run commands on the server can get back in:

```bash
python -m src.cli users list
python -m src.cli users reset-password <name>     # asks for the password (or reads it from standard input)
python -m src.cli users make-admin <name>
python -m src.cli users activate <name>
```
