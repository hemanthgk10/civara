"""The web service: transport only.

Each endpoint parses a request, calls a service, and turns errors into HTTP
codes. No filing logic lives here, which is what keeps `services/` usable with
no web server at all.
"""
