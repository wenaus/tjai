"""Dialog context constants shared by web views, services, and scripts."""

CURRENT_DIALOG_CONTEXT = 'co-code'
TEAMCOMMS_DIALOG_CONTEXT = 'co-teamcomms'
TEAM_BOARD_CONTEXT = 'co-teamcomms-board'
DIALOG_CONTEXTS = (CURRENT_DIALOG_CONTEXT, TEAMCOMMS_DIALOG_CONTEXT)
# The three dialog tags. The database's dialog rule, entry_in_dialog() (migration 0034),
# names them too: a new dialog tag is added there in a migration as well.
DIALOG_TAG = 'ccdialog'
TEAMCOMMS_DIALOG_TAG = 'teamcomms-dialog'
TEAMCOMMS_TRANSCRIPT_TAG = 'shared-dialog'

