from enum import Enum


class ReleaseGroupActions(str, Enum):
	SSHAccess = "SSH Access"
	ManageApps = "Manage Apps"
	DevTools = "Dev Tools"


class ServerActions(str, Enum):
	SSHAccess = "SSH Access"
	DevTools = "Dev Tools"


class SiteActions(str, Enum):
	VisitSite = "Visit Site"
	ViewInDesk = "View in Desk"
	LoginAsAdmin = "Login As Administrator"
	ManageApps = "Manage Apps"
	DevTools = "Dev Tools"


ACTIONS_RULES = {
	"Release Group": {
		ReleaseGroupActions.SSHAccess.value: False,
		ReleaseGroupActions.ManageApps.value: False,
		ReleaseGroupActions.DevTools.value: False,
	},
	"Server": {
		ServerActions.SSHAccess.value: False,
		ServerActions.DevTools.value: False,
	},
	"Site": {
		SiteActions.VisitSite.value: True,
		SiteActions.ViewInDesk.value: False,
		SiteActions.LoginAsAdmin.value: False,
		SiteActions.ManageApps.value: False,
		SiteActions.DevTools.value: False,
	},
}
