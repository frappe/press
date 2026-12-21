from press.press.doctype.press_job.press_job import PressJob
from press.workflow_engine.doctype.press_workflow.decorators import flow, task


class PruneDockerSystemJob(PressJob):
	@flow
	def execute(self):
		self.prune_docker_system()

	@task(queue="long", timeout=8000)
	def prune_docker_system(self):
		self.server_doc._prune_docker_system(throw_on_failure=True)
