"""Repository entry point for the Docker Compose topology contract."""

from agentops_incident_commander.compose_contract import main as local_main
from agentops_incident_commander.production_compose_contract import main as production_main


def main() -> int:
    """Validate both the local lab and production control-plane topologies."""
    local_result = local_main()
    if local_result != 0:
        return local_result
    return production_main()


if __name__ == "__main__":
    raise SystemExit(main())
