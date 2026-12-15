from press.press.doctype.press_job.press_job import PressJob
from press.workflow_engine.doctype.press_workflow.decorators import flow, task


class IncreaseSwapJob(PressJob):
	@flow
	def execute(self):
		self.add_swap_on_server()

	@task(queue="long", timeout=1200)
	def add_swap_on_server(self):
		self.server_doc.increase_swap_locked(swap_size=4, throw_on_failure=True)
