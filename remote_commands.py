class RemoteCommands:

    def __init__(self, ssh_manager):
        self.ssh = ssh_manager

    def execute(self, command):
        status, output, error = self.ssh.execute_command(command)

        if output:
            print(output.rstrip())
        if error:
            print(error.rstrip())

        print(f"[INFO] Exit status: {status}")
        return status == 0