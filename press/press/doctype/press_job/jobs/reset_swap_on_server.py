from press.press.doctype.press_job.press_job import PressJob
from press.workflow_engine.doctype.press_workflow.decorators import flow, task


class ResetSwapOnServerJob(PressJob):
	@flow
	def execute(self):
		self.reset_swap()

	@task(queue="long", timeout=1200)
	def reset_swap(self):
		self.server_doc.reset_swap(now=True)
