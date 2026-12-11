Please download newest version of WebAPI protocols from below link:
https://partners.cqg.com/api-resources/web-api/documentation
The sample's version is 2.303, the last changes were made on 17 Nov 2026

The generater.cmd generates all _pb2.py files for all protocol files in WebAPI, common and cqg_api folders.
google/protobuf/descriptor.proto (protobuf 29.2) is needed only to compile cqg_api/common/message_options.proto;
its _pb2.py comes with the protobuf package in the google folder.

This protoc.exe was downloaded from https://github.com/protocolbuffers/protobuf/releases, 
The sample's version is 29.2 (last updated on Dec 2024)