// Questions for a new chat, by topic. Each new chat shows a few, each from a different topic.
const TOPICS: Record<string, string[]> = {
	speed: [
		'My site has been slow since this morning',
		'Pages fail with 504 Gateway Timeout',
		'Which pages on my site are the slowest?',
		'Why is the desk slow to load today?',
		'Reports take minutes to load',
		'Which database queries slow my site down?',
		'My site got slow after the last update',
		'Why does my site use so much CPU?',
		"Is my site near its plan's request limit?",
		'List views take a long time to open',
	],
	errors: [
		'Submitting a Sales Invoice fails with an error',
		'My site shows a 502 Bad Gateway page',
		'Users get "Not permitted" on a doctype',
		'Saving a document fails with a timestamp error',
		'Print formats fail to render as PDF',
		'Login fails for some of my users',
		'A custom button throws an error on click',
		'My site shows "Internal Server Error"',
		'What does this traceback in my error log mean?',
		'Why do I see "Request Timed Out" on save?',
	],
	updates: [
		'Why did my last bench deploy fail?',
		'My site update failed and was rolled back',
		'Why is my site still on the old bench?',
		'Why is a deploy stuck halfway?',
		'Which app broke the build of my bench?',
		'How do I move my site to the latest version?',
		'Why did migrate fail during the update?',
		'Is there an update waiting for my bench?',
		'What changed in my apps since the last deploy?',
		'My bench build fails on a Python dependency',
	],
	backups: [
		'When did my site last back up successfully?',
		"Why did last night's backup fail?",
		"I can't find the backup option for my site",
		'Are my offsite backups up to date?',
		'Restoring my site from a backup failed',
		'Why are my backups so large?',
		'How long are my backups kept?',
		"Can I restore my site to yesterday's state?",
		'Do my backups include files?',
		'Why is a backup taking so long?',
	],
	jobs: [
		'Background jobs are stuck in the queue',
		'Scheduled jobs stopped running on my site',
		'Emails sit in the queue and never send',
		'Why is the scheduler disabled on my site?',
		'Which background jobs fail most often?',
		'A long report job times out',
		'My data import is stuck in Pending',
		'Why are my workers always busy?',
		"Auto Repeat documents weren't created today",
		"Webhooks from my site aren't firing",
	],
	domains: [
		'My custom domain shows an SSL error',
		"Why isn't my custom domain working yet?",
		'My SSL certificate is about to expire',
		'Emails from my site land in spam',
		'Outgoing emails fail to send',
		"Incoming emails aren't creating documents",
		'How do I point my domain to Frappe Cloud?',
		'My site redirects to the wrong domain',
		'Why does my site show "Site not found"?',
		'Email notifications stopped going out',
	],
	servers: [
		'How much disk space is left on my server?',
		"My server's memory is almost full",
		"Why did my server's CPU spike last night?",
		'Is my database server running out of space?',
		'What uses the most storage on my site?',
		'Should I move to a bigger plan?',
		'My server ran out of disk space',
		'Which site on my server uses the most?',
		'Why did my server restart?',
		"Are all my server's processes running?",
	],
	database: [
		"Why is my site's database so large?",
		'Which tables take the most space?',
		'Can I clean up old logs to free space?',
		'My database is at its plan limit',
		'Find duplicate customers on my site',
		'How many invoices did we make last month?',
		'Why is a query locking my tables?',
		'Which doctypes have the most records?',
		'Are there stuck database transactions?',
		'Why is the Error Log table so big?',
	],
	code: [
		'Where is this error raised in the code?',
		'Which apps and versions are on my bench?',
		'Is this bug fixed in a newer version?',
		"Why doesn't my custom app install on my site?",
		"How does this doctype's validation work?",
		'My app works locally but fails on Frappe Cloud',
		'Which hooks does my custom app add?',
		'Can I install this Marketplace app on my site?',
		'Why did uninstalling an app fail?',
		'What does this server script do?',
	],
	billing: [
		'Why was my bill higher this month?',
		"When does my site's plan renew?",
		'Why was my site suspended?',
		'How much am I paying for each site?',
		'My payment failed. What happens now?',
		"Why can't I add a new site?",
		'Who on my team can access this site?',
		"How do I change my site's plan?",
		'Why does my account show unpaid invoices?',
		'What does my current plan include?',
	],
}

export function pickSuggestions(count = 4): string[] {
	return shuffled(Object.values(TOPICS))
		.slice(0, count)
		.map((topic) => shuffled(topic)[0])
}

function shuffled<T>(items: T[]): T[] {
	const copy = [...items]
	for (let i = copy.length - 1; i > 0; i--) {
		const j = Math.floor(Math.random() * (i + 1))
		;[copy[i], copy[j]] = [copy[j], copy[i]]
	}
	return copy
}
