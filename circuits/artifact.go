package verimask

// Artifact identifies a serialized file by its byte length and SHA-256.
type Artifact struct {
	Bytes  int64  `json:"bytes"`
	SHA256 string `json:"sha256"`
}
