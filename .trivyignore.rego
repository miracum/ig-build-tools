package trivy

import rego.v1

default ignore := false

# temporary, see .grype.yaml. Packages without a fixed version are already ignored via --ignore-unfixed.
ignore if {
	input.PkgName == "tar"
	startswith(input.InstalledVersion, "7.")
}
