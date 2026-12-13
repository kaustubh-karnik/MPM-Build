"""The Docker gate: the only part of MPM that can reach Docker, and it only does what sandboxes need.

Whoever controls the Docker API controls the machine. The api and worker handle untrusted text and code, so
they talk to this small proxy instead (its own container, no secrets, no internet). policy.py decides what is
allowed; main.py forwards it.
"""
